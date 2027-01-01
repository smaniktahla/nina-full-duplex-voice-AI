#!/usr/bin/env python3
"""Live duplex voice prototype (service side). One command: ./run.sh   -> https://<host>:8443/

Reuses the simulator's controller pieces (PromptPolicy / system_prompt / parse_out / TtsModel, backchannel logic) and its best
prompt-only configuration: append-only history + state tags, silence-probability gate 0.3, speak-gate 0.95.

Browser <-> server (WebSocket /ws):
  browser -> server  binary: 16 kHz mono int16 PCM, ~40 ms frames          text JSON: {t: stop|reset|hello}
  server  -> browser binary: [u32 LE sample rate][int16 PCM] TTS audio      text JSON: stt / state / assistant / cancel / duck / log
"""
import asyncio
import wave
import io
import json
import numpy as np
import os
import random
import re
import ssl
import struct
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import aiohttp
from aiohttp import web

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
from duplex.hybrid import is_backchannel, norm_words           # noqa: E402
from duplex.llama import Llama, prob_of                       # noqa: E402
from duplex.loop import PromptPolicy, TtsModel, THINK_PREFIX, chat, is_filler, parse_out, system_prompt  # noqa: E402
NEEDLE_DIR = os.environ.get("NEEDLE_DIR") or next((p for p in (os.path.join(HERE, "..", "needle-voice"), os.path.expanduser("~/needle-voice")) if os.path.isdir(p)), "")
sys.path.insert(0, NEEDLE_DIR)
from needle_voice import telemetry as needle_telemetry         # noqa: E402  Needle owns the session lifecycle + its event log
from needle_voice.session import ACTIVE, DORMANT, IDLE, SUSPENDED, SessionConfig, SessionManager  # noqa: E402
from stt_stream import StreamingSTT                           # noqa: E402
import wake_diag                                                                         # noqa: E402
from wake import PHRASE_WAKE, WAKE_TOKENS, WORDS as WAKE_WORDS, WakeDetector            # noqa: E402
import responder                                                                         # noqa: E402
import awake_wake                                                                         # noqa: E402
from needle_voice import navigation_ops, random_ops                               # noqa: E402
import tools as tools_mod                                                                  # noqa: E402
import vision  # noqa: E402
import identity  # noqa: E402
import presence  # noqa: E402
import memory  # noqa: E402
import questions  # noqa: E402
import sightings  # noqa: E402
import camera_screen  # noqa: E402
import status as status_mod  # noqa: E402
import frigate_vision  # noqa: E402
import activity  # noqa: E402
import route_screen  # noqa: E402
import camera_router  # noqa: E402
import auth  # noqa: E402
import proactive  # noqa: E402
import notes_tool                                              # noqa: E402
from tools import ask_hermes, calendar, ha_say, hermes_key, weather, web_search          # noqa: E402

CFG = dict(
    llama=os.environ.get("NINA_LLAMA_URL", "http://localhost:8080"), tick_ms=600, sentinel="~", gate_lo=0.3, gate_hi=0.95,
    stt_model=os.environ.get("STT_MODEL", "base.en"), voice=os.path.join(HERE, "voices", "en_US-lessac-medium.onnx"),
    port=int(os.environ.get("PORT", "8443")), temp=0.2,
)
WAKE_GREETINGS = os.environ.get("WAKE_GREETING", "Hey, what's up?|Yeah, what's up?|Hey! What can I do for you?")
BARGE = re.compile(r"\b(wait|stop|hold on|hang on|pause|never ?mind|shut up|be quiet|enough|cancel that)\b", re.I)
LIVE_NOTE = ("\nThis is a live spoken conversation with one person. Speak naturally and helpfully in plain spoken English (no markdown, "
             "no lists). Keep each spoken chunk to one natural clause.\n"
             "Timers: use @timer with the user request verbatim to set, cancel, label, or check a timer. Never claim a timer is set without a tool result. "
             "Current time questions -> @clock with the request. The clock tool uses the household timezone. "
             "TOOLS (they run in the background; keep talking while they work). ROUTING: anything about the home (lights, switches, "
             "temperatures, what's on) or current weather -> '@ha <request in plain words>'; weather forecasts -> "
             "'@weather today' / '@weather tomorrow' / '@weather week'; the user's calendar -> '@calendar today' / '@calendar tomorrow' / "
             "'@calendar week'; random numbers, coin flips, dice and picking between options -> '@random <the request in plain words>' (a real random-number service answers: NEVER invent a random result yourself); requested movies and shows (status of requests, whether something is in Plex yet, stalled or failed downloads) -> '@media <the request in plain words>' (a real lookup answers: NEVER guess a status). These answer in under a second: NEVER use @search or @hermes for weather, calendar or home questions. "
             "@ha is ONLY for devices, sensors, the time and current weather: never use it for personal facts or general questions. Only if those fail, escalate. For the rest: "
             "(a) @search <query> looks something up on the web and returns in a few seconds: use it for anything current or that you "
             "are unsure of (news, prices, recent facts, weather, scores). "
             "(b) @hermes <task> hands a harder job to a deeper-thinking agent that can take 30 seconds to several minutes: use it for "
             "research, analysis, multi-step or homelab tasks. Write the tag after a very short spoken acknowledgement, e.g. "
             "'Let me check. @search who won the world series'. Results arrive later as [search #n done: ...] or [hermes #n done: ...]; "
             "then tell the user the answer briefly in your own spoken words, using ONLY facts present in the result: if it lacks a detail the user asked about, say it wasn't in the result (offer to dig deeper with @hermes) rather than filling in from memory. A home result starts with [DONE] (it happened, verified) or [NOT DONE] (it did NOT happen or is unconfirmed): say only what that sentence says, never claim an action you were not told was done, never re-issue it yourself, and relay a question like 'Did you mean...?' to the user in full. Never invent results and never claim to have searched "
             "without the tag. Do not use a tool for chit-chat or things you know well.\n"
             "LONG-TERM MEMORY: when the user tells you a lasting personal fact (address, family names, preferences, routines), say a short "
             "acknowledgement then '@remember <the fact as a complete sentence>'. Only what the user actually said. '@forget <words>' removes it. "
             "A statement about the user ('My address is...') is NOT a question: acknowledge it, don't answer as if asked. Wait for the user to "
             "finish their sentence before replying.\n"
             "Pending tasks appear as {pending: #id kind \"task\" ...}. If the user refines, narrows or changes what they want from a pending "
             "task, do NOT start a new tool: say a short acknowledgement then '@revise #<id> <the refinement in your own words>' "
             "(for a search give the full new query). If they drop it (never mind / cancel that), say so then '@cancel #<id>'.")
TOOL_RE = re.compile(r"@(search|hermes|ha|weather|calendar|timer|clock|random|revise|cancel|remember|forget|notes)\b[:\s]*(.*)$", re.S)
if notes_tool.enabled():
    LIVE_NOTE += notes_tool.PROMPT
SESSION_LOG = os.environ.get("SESSION_LOG", os.path.expanduser("~/.local/share/needle_voice/sessions.jsonl"))
BAN_TOKENS = ["...", "\u2026", "-", "_", "~"]                 # NOT . , ! ? : forced speech must be able to finish its sentence
DANGLING = re.compile(r"(?:\b(?:a|an|the|to|of|in|on|at|for|with|and|but|or|if|is|are|was|were|be|my|your|his|her|its|our|their|that|this|it's|i'm|you're|about|from|into|than|as|by|so)|\d|,)\s*$", re.I)   # ends mid-phrase
DANGER = re.compile(r"\b(bleach|ammonia|fire|gas leak|knife|electric|plug|burn|choke|poison|danger|hurt|poisonous|toxic)\b", re.I)
import claims                                                                                  # noqa: E402  which deterministic tool claims a request (claims.py)

RESPONDER = os.environ.get("RESPONDER", "0") == "1"      # reply = ONE clean generation spoken per sentence, decoupled from the tick loop
PROFILE = os.environ.get("PROFILE", os.path.expanduser("~/.local/share/needle_voice/profile.json"))


def known_names():
    """Display names of the enrolled voices, to tell an introduction ("I'm Alex") from other words."""
    try:
        from speaker_id import store
        return [p.get("display_name", "") for p in store.list_profiles()]
    except Exception:                                                     # noqa: BLE001  optional: introductions by "my name is" still work
        return []


_records = None
_continuity = None


def world_records():
    """The shared people records, opened once; None (and no record keeping) if the database can't be used."""
    global _records
    if _records is None:
        try:
            from world.records import Records
            from speaker_id import store
            r = Records()
            r.seed(store.list_profiles())
            r.purge()
            r.import_legacy(load_facts())
            _records = r
        except Exception as e:                                                # noqa: BLE001
            log("people records unavailable:", type(e).__name__)
    return _records


def presence_continuity():
    """One for the whole server, so it carries across conversations and connections."""
    global _continuity
    if _continuity is None:
        _continuity = presence.Continuity(world_records())
    return _continuity


def load_facts():
    try:
        return list(json.load(open(PROFILE)).get("facts", []))
    except Exception:                                                     # noqa: BLE001
        return []


PLAYBACK_MARGIN_S = float(os.environ.get("PROACTIVE_PLAYBACK_MARGIN", "0.5"))

def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


class Shared:
    """Loaded once: whisper, piper, tokenizer ids, executors."""

    def __init__(self):
        from faster_whisper import WhisperModel
        from tts_engine import Tts
        log("loading whisper", CFG["stt_model"])
        self.whisper = WhisperModel(CFG["stt_model"], device="cpu", compute_type="int8", cpu_threads=4)
        self.stt_pool = ThreadPoolExecutor(max_workers=1)
        log("loading TTS", os.environ.get("TTS", "kokoro"))
        self.tts_engine = Tts(here=HERE)
        log("TTS ready:", self.tts_engine.kind, self.tts_engine.device, "rate", self.tts_engine.rate)
        self.tts_pool = ThreadPoolExecutor(max_workers=1)
        try:
            from speaker_id.client import SpeakerClient                     # transcript speaker labels; optional, fail-open
            self.speaker = SpeakerClient(log=log)
        except Exception as e:                                              # noqa: BLE001
            log("speaker labels unavailable:", repr(e)[:80])
            self.speaker = None
        self.sample_rate = self.tts_engine.rate
        ll = Llama(CFG["llama"])
        self.sid = ll.tokenize(CFG["sentinel"])[0]
        import urllib.request as _u
        self.eos = json.load(_u.urlopen(_u.Request(CFG["llama"] + "/tokenize", data=json.dumps({"content": "<|im_end|>", "parse_special": True}).encode(),
                                                  headers={"Content-Type": "application/json"}), timeout=10))["tokens"][0]
        try:
            # Pinning to a fixed slot is wrong: another client may already hold it and our request would queue behind it. Unpinned, the
            # server gives us an idle slot and prompt-cache affinity keeps us on our own one.
            self.voice_slot = int(os.environ.get("VOICE_SLOT", "-1"))
        except Exception:                                                        # noqa: BLE001
            self.voice_slot = -1
        try:
            n_slots = len(ll.get_json("/slots"))
        except Exception:                                                        # noqa: BLE001
            n_slots = 0
        log("llama-server has %d slot(s); voice requests are %s" % (n_slots, ("pinned to slot %d" % self.voice_slot) if self.voice_slot >= 0 else "unpinned (the server assigns an idle slot)"))
        self.ban = sorted({self.sid} | {ll.tokenize(t)[0] for t in BAN_TOKENS if len(ll.tokenize(t)) == 1})
        import numpy as np
        self.whisper.transcribe(np.zeros(16000, np.float32), language="en")      # warm-up
        try:
            hermes_key()
        except Exception as e:                                                       # noqa: BLE001
            log("hermes key unavailable (hermes tool will fail):", e)


class Session:
    def __init__(self, ws, sh: Shared, http: aiohttp.ClientSession):
        self.ws, self.sh, self.http = ws, sh, http
        self.dashboard_browser = None
        self.loop = asyncio.get_running_loop()
        self.t0 = self.loop.time()
        self.stt = StreamingSTT(shared_model=sh.whisper, executor=sh.stt_pool, on_event=self.on_stt,
                                sens=float(os.environ.get("SENS", "0.4")), hotwords=tools_mod.stt_hotwords())
        self.stt.keep_trivial = lambda: bool(self.question) or tools_mod.schedule_awaiting() or self.route_offer_fresh()
        self.tts = TtsModel()
        self.tts.WPS = 2.6
        self.reset_conv()
        self.gen = 0
        self.llm_task = None
        self.duck = False
        self.tasks = []
        self.state = "LISTENING"
        self.barge_fired = False
        self.tts_jobs = []
        self.jobs, self.job_n, self.job_tasks = [], 0, set()
        self.voice = self.sh.tts_engine.default_voice
        wake = os.environ.get("WAKE", "hey_nina")
        self.sess = SessionManager(SessionConfig(wake_enabled=wake != "off", wake_word=wake if wake != "off" else "hey_nina",
                                                  active_timeout_s=float(os.environ.get("TIMEOUT", "25")),
                                                  idle_timeout_s=float(os.environ.get("IDLE_TIMEOUT", "20")),
                                                  suspend_ttl_s=float(os.environ.get("SUSPEND_TTL", "300"))), emit=self.on_session_event)
        self.slept_at = time.monotonic()
        self.notes = notes_tool.NotesTool(self, CFG["llama"], http)
        self.cont_n = 0
        self.last_chunk = ""
        self.wake_det, self.dismiss_buf, self.wake_grace_until, self.wake_clean = None, "", 0.0, True
        self.closed = False
        self.sbuf, self.sbuf_timer, self.resp_started = "", None, False
        self.resp_task, self.convo, self.cur_rid, self.last_final = None, [], "-", ""
        self.question, self.play_end = None, 0.0              # open proactive question; loop time the sent speech finishes playing

    def now(self):
        return (self.loop.time() - self.t0) * 1000

    def route_offer_fresh(self):
        active = tools_mod.route_store().get() if self.route_offer else None
        return bool(active and active.id == self.route_offer[0] and time.monotonic() < self.route_offer[1])

    async def route_eta(self, text, trip=None):
        gen = self.gen
        result = await tools_mod.nav_request(self.http, text, trip=trip)
        if trip and gen == self.gen and trip.field:
            self.event_trip = (trip, time.monotonic() + tools_mod.OFFER_TTL_S)
        if "Want me to show it on the kitchen screen?" in result:
            active = tools_mod.route_store().get()
            if active:
                self.route_offer = (active.id, time.monotonic() + tools_mod.OFFER_TTL_S)
            question = "Want me to show it on this screen?" if route_screen.target(self.display_peer, screen=self.display_screen) else "Which screen should I show it on?"
            result = result.replace("Want me to show it on the kitchen screen?", question)
        return result

    async def route_display(self, text):
        from needle_voice import display_ops
        offered = self.route_offer_fresh()
        self.route_offer = None
        browser = route_screen.target(self.display_peer, text, self.display_screen)
        if display_ops.parse(text, offered) == "show":
            if browser:
                return await route_screen.show(self.http, browser)
            return "[NOT DONE] Tell me which screen to show the map on."
        return await tools_mod.display_request(self.http, text, offered=offered)

    @staticmethod
    def camera_intent(text):
        if camera_screen.requested(text):
            return "camera_live", text
        if intent := sightings.intent(text):
            return "sighting", intent
        if frigate_vision.intent(text):
            return "frigate", text
        return None

    def route_camera(self, text):
        """Ask the model, while the sentence is still fresh, whether answering it needs this screen's camera."""
        self.camera_route = None
        if self.camera_request or self.sess.state != ACTIVE or len(text.split()) < 2 or self.notes.dictating():
            return
        here = proactive.endpoint_name(getattr(self, "display_screen", None), getattr(self, "display_peer", None))
        if vision.configured() or identity.enabled(here):
            self.camera_route = (text, asyncio.ensure_future(camera_router.classify(self.http, CFG["llama"], text)))

    async def take_camera_route(self):
        if not self.camera_route:
            return
        (text, task), gen, self.camera_route = self.camera_route, self.gen, None
        kind = await task
        if kind and gen == self.gen and (kind == "who" or vision.configured()):  # not interrupted while asking
            log("CAMERA ROUTE: %s" % kind)
            self.camera_request = ("vision" if kind == "look" else "who", text)

    def reset_conv(self):
        self.belief = presence.Belief(known_names(), world_records(), presence_continuity())   # a new conversation
        self.spk = self.spk_task = self.face_task = None
        self.typed_last = False
        self.question_due = False          # a direct question the tick model has not answered yet
        self.route_offer = None
        self.event_trip = None
        self.dashboard_task = None
        self.direct_reply = False
        self.camera_request = None
        self.camera_route = None           # the model's pending "does this need the camera?" answer for the latest sentence
        self.pol = PromptPolicy("append_state", CFG["sentinel"], CFG["tick_ms"])
        facts = memory.facts_for(world_records())                        # nobody is identified yet: household facts only
        self.told = None                                                   # (person, conversation) last given personal facts
        self.pol.sys = chat("system", system_prompt(CFG["sentinel"], CFG["tick_ms"], True) + LIVE_NOTE
                            + (("\nHOUSEHOLD FACTS (long-term memory, use them; don't recite them unprompted):\n- " + "\n- ".join(facts)) if facts else ""))
        self.user_buf, self.last_word_ms, self.note_once, self.answer_open = "", 0.0, "", False
        self.held_n = 0                                                  # replies held back while the user was mid-utterance and not yet re-asked (see the tick)
        self.held_asked_at = None                                        # when we last said a fact was being held until we know who they are

    async def send(self, **m):
        try:
            await self.ws.send_str(json.dumps(m))
        except Exception:
            pass

    async def announce(self, text, interaction_id):
        """Proactive speech (proactive.py): spoken at once on this endpoint, no wake word, no listening window."""
        log("PROACTIVE announce id=%s chars=%d" % (interaction_id, len(text)))                   # the text itself is never logged
        self.resp_started = False
        self.speak(text, final=True)
        await self.send(t="assistant", text=text, proactive=interaction_id)

    async def ask(self, question, interaction_id, timeout):
        """One proactive question (proactive.py): speak it with the mic ignored, then hear exactly one utterance, no wake word.
        Returns {"status": "heard", "transcript"} or timeout / cancelled / unavailable. The utterance never reaches the model."""
        # asleep, an utterance in progress is room noise being checked for the wake phrase, not someone talking to her
        if self.question or self.notes.dictating() or (self.stt.in_utt and not self.sess.asleep) or self.stt.pending or self.user_buf \
                or (self.llm_task and not self.llm_task.done()) or self.tts.speaking(self.now()):
            return {"status": "unavailable", "reason": "busy"}
        if self.closed or self.ws.closed:
            return {"status": "unavailable", "reason": "disconnected"}
        log("PROACTIVE ask id=%s chars=%d" % (interaction_id, len(question)))
        q = self.question = {"listening": False, "result": self.loop.create_future()}
        # The household-name bias made a plain "yes" decode as something else (or nothing). Decode the answer unbiased, and do not
        # bias toward the answer words either: that could turn noise into permission.
        hotwords, self.stt.hotwords = self.stt.hotwords, None
        try:
            await self.announce(question, interaction_id)
            await asyncio.wait(list(self.tts_jobs), timeout=20) if self.tts_jobs else None
            # the audio is sent faster than it plays: wait until the client has finished speaking it, plus its buffer
            await asyncio.wait([q["result"]], timeout=max(0.0, self.play_end - self.loop.time()) + PLAYBACK_MARGIN_S)
            if not q["result"].done():
                self.stt.reset_utt()
                self.stt.pending, self.stt.listen_only, self.stt.boost = [], False, 1.0
                q["listening"] = True
                await self.send(t="question", id=interaction_id, listening=True)
                await asyncio.wait([q["result"]], timeout=timeout)
            if not q["result"].done() and self.stt.in_utt:                # they started answering just before the deadline
                await asyncio.wait([q["result"]], timeout=4)
            result = q["result"].result() if q["result"].done() else {"status": "timeout"}
        finally:
            self.question, self.stt.hotwords = None, hotwords
            self.stt.reset_utt()
            self.stt.pending = []
            self.sync_listen_mode()
            await self.send(t="question", id=interaction_id, listening=False)
        log("PROACTIVE ask id=%s ended: %s" % (interaction_id, result["status"]))      # never the transcript
        return result

    def answer_question(self, status, **kw):
        if self.question and not self.question["result"].done():
            self.question["result"].set_result(dict(status=status, **kw))

    def set_state(self, s):
        if s != self.state:
            log("STATE", self.state, "->", s)
            self.state = s
            asyncio.ensure_future(self.send(t="state", state=s))

    # ------------------------------------------------------------ STT callbacks (event loop thread)
    def on_stt(self, kind, text):
        if self.question:                                    # a proactive question owns the microphone: nothing reaches wake or the model
            if self.question["listening"] and kind == "final" and text.strip():
                self.stt.pending = []
                self.answer_question("heard", transcript=text.strip())
            return
        if kind == "wake_check":
            if self.sess.asleep and self.phrase_mode:
                matched = bool(re.search(PHRASE_WAKE[self.sess.cfg.wake_word], text.strip(), re.I))
                wake_diag.record("wake_decision", matched=matched, text=text)
                if matched:
                    log("WAKE PHRASE heard")
                    wake_diag.note("last_activation")
                    self.stt.listen_only = False
                    asyncio.ensure_future(self.activate("wake_phrase"))
                    bare = not [w for w in text.split() if re.sub(r"[^a-z]", "", w.lower()) not in WAKE_TOKENS]
                    if bare:                                                  # "Hey Nina" alone: greet; "Hey Nina, <command>" goes straight to the command
                        asyncio.ensure_future(self.greet())
                else:
                    log("(speech while asleep: not the wake phrase)")        # the text itself is never logged or kept
            return
        if self.sess.asleep:
            return
        if kind == "speech_start":
            return
        if kind == "final":
            if self.phrase_mode and self.state != "SPEAKING":
                # "Hey Nina" while already awake (IDLE after a quiet spell, or ACTIVE): code engages the session instead of leaving it to the reply model
                w = awake_wake.classify(text, PHRASE_WAKE[self.sess.cfg.wake_word], WAKE_TOKENS)
                if w:
                    log("(wake phrase while awake: %s)" % w)
                    asyncio.ensure_future(self.activate("wake_phrase"))              # IDLE -> ACTIVE; ACTIVE: restarts the inactivity clock
                    if w == "bare":
                        self.stt.pending, self.user_buf = [], ""                      # greet() stays quiet if the user "already started talking"
                        self.stt.reset_utt()
                        asyncio.ensure_future(self.greet())
                        return
            if self.dashboard_browser and text.strip() and not self.notes.dictating():
                self.dashboard_task = asyncio.ensure_future(tools_mod.dashboard_utterance(self.http, self.dashboard_browser, text))
            self.notes_utterance(text)
            self.typed_last = False
            screen = self.screen_name()
            self.belief.enter(screen, self.now() / 1000, identity.enabled(screen))
            self.belief.heard(text, self.now() / 1000)
            self.keep_released()
            self.utt_n = getattr(self, "utt_n", 0) + 1
            asyncio.ensure_future(self.send(t="stt", kind=kind, text=text, id=self.utt_n))
            audio = getattr(self.stt, "final_audio", None)
            if audio is not None and text.strip():
                self.spk_task = asyncio.ensure_future(self.label_speaker(self.utt_n, audio))
                self.start_face_match()
        else:
            asyncio.ensure_future(self.send(t="stt", kind=kind, text=text))
        if kind == "partial":
            log("STT partial:", text)
            speaking = self.tts.speaking(self.now()) or self.llm_task is not None
            tail = " ".join(text.split()[-6:])
            if speaking and not self.barge_fired and BARGE.search(tail):
                self.barge_fired = True
                self.interrupt("barge-in keyword: %r" % BARGE.search(tail).group(0))
        elif kind == "final":
            log("STT final:  ", text)
            self.last_final = text
            self.camera_request = self.camera_intent(text)
            if len(text.split()) >= 2:
                self.sess.on_user_utterance(text)
            self.question_due = self.sess.state == ACTIVE and questions.direct_question(text)
            self.route_camera(text)
            self.barge_fired = False
            if self.duck:
                self.duck = False
                asyncio.ensure_future(self.send(t="duck", on=False))

    # ------------------------------------------------------------ barge-in / cancellation
    def interrupt(self, why):
        log("INTERRUPT:", why)
        self.dashboard_task = None
        self.gen += 1                                   # everything generated before now is obsolete
        if self.llm_task and not self.llm_task.done():
            self.llm_task.cancel()
        for j in self.tts_jobs:
            j.cancel()
        self.tts_jobs = []
        self.sbuf, self.resp_started = "", False
        if self.sbuf_timer:
            self.sbuf_timer.cancel()
        self.tts.cancel(self.now())
        self.answer_open = False
        self.note_once = "{you were interrupted and your speech was cancelled; do not resume it unless asked}"
        self.stt.boost = 1.0
        asyncio.ensure_future(self.send(t="cancel", why=why))
        self.set_state("INTERRUPTED")

    # ------------------------------------------------------------ TTS
    def speak(self, text, final=False):
        """Queue assistant words. The first chunk of a response is spoken at once; later chunks are joined into clauses so the
        voice doesn't stutter (flush on punctuation, >=6 words, a silent tick, or 0.9 s)."""
        now = self.now()
        self.sess.engage("assistant_spoke")
        self.tts.say(now, text)                                  # state/tag accounting happens immediately
        self.sbuf = (self.sbuf + " " + text).strip()
        if self.sbuf_timer:
            self.sbuf_timer.cancel()
        if (not self.resp_started) or final or re.search(r"[,.;:?!][\"')]*$", self.sbuf) or len(self.sbuf.split()) >= 6:
            self.flush_speech()
        else:
            self.sbuf_timer = self.loop.call_later(0.9, self.flush_speech)

    def flush_speech(self):
        if self.sbuf_timer:
            self.sbuf_timer.cancel()
            self.sbuf_timer = None
        text, self.sbuf = self.sbuf, ""
        if not text:
            return
        self.resp_started = True
        gen = self.gen
        q = asyncio.Queue()

        def synth():
            try:
                for pcm in self.sh.tts_engine.synth(text, self.voice):
                    self.loop.call_soon_threadsafe(q.put_nowait, pcm)
            except Exception as e:                                                  # noqa: BLE001  never a silent reply
                log("TTS FAILED for %r: %s: %s" % (text[:60], type(e).__name__, str(e)[:100]))
                self.loop.call_soon_threadsafe(asyncio.ensure_future, self.send(t="tts_error", text=text[:80]))
            finally:
                self.loop.call_soon_threadsafe(q.put_nowait, None)

        async def pump():
            self.loop.run_in_executor(self.sh.tts_pool, synth)
            while True:
                b = await q.get()
                if b is None or gen != self.gen:
                    break
                try:
                    await self.ws.send_bytes(struct.pack("<I", self.sh.sample_rate) + b)
                    self.play_end = max(self.play_end, self.loop.time()) + len(b) / (2 * self.sh.sample_rate)
                except Exception:
                    break

        self.tts_jobs.append(asyncio.ensure_future(pump()))
        self.tts_jobs = [j for j in self.tts_jobs if not j.done()]

    # ------------------------------------------------------------ LLM
    async def llm(self, prompt, forced, cont=False):
        body = {"prompt": prompt, "n_predict": 110 if forced else 30, "n_probs": 8, "temperature": CFG["temp"], "cache_prompt": True,
                "stream": True, "stop": ["<|im_end|>"]}
        if cont:
            # finish the unfinished sentence in ONE call: the model must not be able to end its turn after a single word (it did, one
            # word per tick), so ban end-of-turn and stop at the sentence end instead
            body.update(n_predict=40, stop=["\n", ".", "!", "?"])
        if self.sh.voice_slot >= 0:
            body["id_slot"] = self.sh.voice_slot
        if forced:
            body["logit_bias"] = [[i, False] for i in self.sh.ban] + ([[self.sh.eos, False]] if cont else [])
        text, first_top, t0, ttft, stop_word = [], None, time.perf_counter(), None, ""
        async with self.http.post(CFG["llama"] + "/completion", json=body) as r:
            async for raw in r.content:
                line = raw.decode().strip()
                if not line.startswith("data:"):
                    continue
                d = json.loads(line[5:])
                if d.get("content"):
                    ttft = ttft or time.perf_counter() - t0
                    text.append(d["content"])
                if first_top is None and d.get("completion_probabilities"):
                    first_top = [(x["id"], x["logprob"]) for x in d["completion_probabilities"][0].get("top_logprobs", [])]
                if d.get("stop") and d.get("stopping_word") in (".", "!", "?"):
                    stop_word = d["stopping_word"]
        out = "".join(text).rstrip()
        return {"text": out + stop_word if out else out, "first_top": first_top or [], "ms": (time.perf_counter() - t0) * 1000}

    async def say_result(self, events):
        """Tool results are spoken by a clean one-shot request, NOT by the tick-format history: that history teaches the model to emit a few
        words and end its turn, which is what chopped results into 'You have a tour at / twelve-thirty, an S / BA / payment / at...'."""
        lines = "\n".join("The user asked: %s\nThe %s tool returned: %s" % (self.job_title(j), j["kind"], j["res"][:1500]) for j in events)
        prompt = (chat("system", "You are Nina, a friendly voice assistant. Reply in plain spoken English, at most two short sentences, no markdown, no lists, "
                       "no symbols. Say numbers and times the way people say them. For public venue results, ask for the city if more than one venue could match. Use only facts from the tool result; if it does not contain what was asked, "
                       "say so briefly. If the tool result ends with a question (for example an offer to show something), keep that question and ask it as the last thing you say.") +
                      chat("user", lines + "\nTell the user the answer now.") + THINK_PREFIX)
        body = {"prompt": prompt, "n_predict": 100, "temperature": 0.2, "cache_prompt": True, "stop": ["<|im_end|>", "\n"]}
        t0 = time.perf_counter()
        async with self.http.post(CFG["llama"] + "/completion", json=body) as r:
            d = await r.json()
        return {"text": d.get("content", "").strip(), "first_top": [], "ms": (time.perf_counter() - t0) * 1000}

    # ------------------------------------------------------------ responder (RESPONDER=1)
    def convo_add(self, role, text):
        text = (text or "").strip()
        if text and not (self.convo and self.convo[-1] == (role, text)):
            self.convo.append((role, text))
            self.convo = self.convo[-16:]
            if role == "assistant":
                self.belief.nina_said(text, self.now() / 1000)

    def start_responder(self, user_said, hint, now):
        rid = uuid.uuid4().hex[:8]
        self.cur_rid = rid
        tools_mod._home["parent_rid"] = rid
        user_said = user_said or self.last_final
        log("RESPOND rid=%s decision-tick=%.1fs hint=%r user=%r final-stt=%r" % (rid, now / 1000, hint[:40], user_said[:80], self.last_final[:80]))
        self.sess.engage("assistant_spoke")
        self.resp_task = asyncio.ensure_future(self.respond(self.gen, rid, user_said))
        self.llm_task = self.resp_task                      # interrupt() cancels it

    async def respond(self, gen, rid, user_said):
        t0 = time.perf_counter()
        me = asyncio.current_task()
        line = await self.who_is_here()
        facts, withheld = self.recall()
        note = "\n".join(x for x in (self.note_once, line, withheld) if x)
        prompt = responder.build_prompt(chat, THINK_PREFIX, responder.persona(facts), self.convo, user_said or "(the user said something unclear)",
                                        note)
        body = {"prompt": prompt, "n_predict": 120, "temperature": 0.4, "cache_prompt": True, "stream": True, "stop": ["<|im_end|>"]}
        if self.sh.voice_slot >= 0:
            body["id_slot"] = self.sh.voice_slot
        first_audio = []

        async def stream():
            async with self.http.post(CFG["llama"] + "/completion", json=body) as r:
                async for raw in r.content:
                    line = raw.decode().strip()
                    if line.startswith("data:"):
                        d = json.loads(line[5:])
                        if d.get("content"):
                            yield d["content"]

        async def on_sentence(s, first):
            if gen != self.gen:
                return False
            if first:
                first_audio.append(time.perf_counter() - t0)
            self.speak(s, final=True)
            self.set_state("SPEAKING")
            self.last_chunk = s
            self.sess.add_turn("assistant", s)
            self.notes.capture("assistant", s)
            await self.send(t="assistant", text=s)
            return True

        spoken = []
        try:
            spoken = await responder.generate(stream(), on_sentence)
            if spoken and gen == self.gen:
                self.convo_add("user", user_said)
                self.convo_add("assistant", " ".join(spoken))
        except asyncio.CancelledError:
            log("RESPOND rid=%s cancelled after %d sentence(s)" % (rid, len(spoken)))
        except Exception as e:                                                  # noqa: BLE001
            log("RESPOND rid=%s ERROR %s: %s" % (rid, type(e).__name__, e))
        finally:
            if self.llm_task is me:
                self.llm_task = None
            log("RESPOND rid=%s done: %d sentence(s), first audio queued %s, total %.0f ms: %r" % (
                rid, len(spoken), ("%.0f ms" % (first_audio[0] * 1000)) if first_audio else "never", (time.perf_counter() - t0) * 1000, " ".join(spoken)[:200]))

    # ------------------------------------------------------------ tools (background, never block the loop)
    def pending_tag(self, now):
        return " ".join('{pending: #%d %s "%s" %ds%s}' % (j["id"], j["kind"], self.job_title(j)[:70], (now - j["t0"]) / 1000,
                                                       (" rev%d" % j["rev"]) if j["rev"] else "")
                        for j in self.jobs if not j["done"])

    @staticmethod
    def job_title(j):
        return j["goal"] + ((" | focus: " + "; ".join(j["refine"])) if j["refine"] else "")

    def compose(self, j):
        """What the tool actually receives: conversation context + original request + every refinement. Owned by code,
        independent of the model's token history, so a revision never loses the original ask."""
        if j["kind"] != "hermes":
            return j["goal"]
        ctx = " ".join("%s: %s" % ("User" if w == "user" else "Assistant", t) for w, t in self.sess.context(8))
        out = "Conversation so far: %s\nOriginal request: %s" % (ctx, j["goal"])
        if j["refine"]:
            out += "\nThe user has since refined the request. Apply this focus: " + "; ".join(j["refine"])
        return out

    def take_results(self, now, text, silent_ms, speaking):
        """Deterministic delivery: finished results are queued and handed to the model only when the user is quiet and the
        assistant is not talking, so a result never lands mid-sentence and the model never has to remember it."""
        if text or speaking or self.stt.in_utt or self.stt.pending or silent_ms < 900:
            return []
        ev = [j for j in self.jobs if j["done"] and not j["told"]]
        for j in ev:
            j["told"] = True
            self.sess.task_told(j["id"])
        return ev

    def _launch(self, j):
        rev, gen = j["rev"], self.gen

        async def run():
            try:
                k, g = j["kind"], j["goal"]
                res = await (weather(self.http, g) if k == "dashboard_weather" else self.notes.finish(g) if k == "notes" else web_search(self.http, g) if k == "search" else
                             tools_mod.public_venue_search(self.http, g) if k == "venue_search" else ha_say(self.http, g) if k == "ha" else
                             weather(self.http, g) if k == "weather" else calendar(self.http, g, browser=self.dashboard_browser or "") if k == "calendar" else
                             tools_mod.timer_request(self.http, g) if k == "timer" else
                             tools_mod.clock_request(self.http, g) if k == "clock" else
                             tools_mod.routine_request(self.http, g) if k == "routine" else
                             tools_mod.team_request(self.http, g) if k == "team" else
                             tools_mod.random_request(self.http, g) if k == "random" else
                             tools_mod.media_request(self.http, g) if k == "media" else
                             self.route_display(g) if k == "display" else
                             self.route_eta(g, j.get("trip")) if k in ("nav", "calendar_eta") else
                             camera_screen.show(self.http, self.display_peer, self.display_screen) if k == "camera_live" else
                             vision.describe(self.http, proactive.endpoint_name(self.display_screen, self.display_peer), g, self.display_peer, self.display_screen) if k == "vision" else
                             sightings.answer_with_popup(g) if k == "sighting" else
                             camera_screen.answer(self.http, self.display_peer, g, self.display_screen) if k == "frigate" else
                             self.schedule_turn(g) if k == "schedule" else
                             ask_hermes(self.http, self.compose(j)))
            except asyncio.CancelledError:
                return
            except Exception as e:                                          # noqa: BLE001
                res = "(%s failed: %s)" % (j["kind"], str(e)[:80])
            if j["rev"] != rev or j["cancelled"]:
                return                                                       # superseded by a revision / cancelled: drop it
            j["res"], j["done"] = res, True
            self.sess.finish_task(j["id"])
            dt = (self.now() - j["t0"]) / 1000
            log("TOOL #%d %s done in %.1fs (rev %d) req=%s: %s" % (j["id"], j["kind"], dt, rev, (tools_mod._home.get("last_rid") if j["kind"] == "ha" else "-"), ("[scene description]" if j["kind"] in ("vision", "frigate") else res[:160])))
            if j["kind"] in ("dashboard_weather", "calendar_eta") and gen != self.gen:
                j["told"] = True
                self.sess.task_told(j["id"])
                return
            if j["kind"] in ("schedule", "team", "dashboard_weather", "calendar_eta"):
                # a read-back / confirmation is spoken exactly as code wrote it: the reply model must not paraphrase a time, title or calendar
                j["told"] = True
                self.sess.task_told(j["id"])
                self.convo_add("user", j["goal"])
                reply = res.removeprefix("[DONE] ").removeprefix("[NOT DONE] ") if k == "calendar_eta" else res
                self.convo_add("assistant", reply)
                self.sess.add_turn("assistant", reply)
                self.speak(reply, final=True)
                self.set_state("SPEAKING")
                await self.send(t="assistant", text=reply)
            await self.send(t="tool", id=j["id"], kind=j["kind"], task=self.job_title(j), status="done", secs=round(dt, 1))

        t = asyncio.ensure_future(run())
        j["aio"] = t
        self.job_tasks.add(t)
        t.add_done_callback(self.job_tasks.discard)

    async def schedule_turn(self, text):
        """One scheduling turn. The speaker is whoever speaker recognition identified for THIS utterance (waited for briefly); unknown = Nina asks which calendar."""
        who = None
        task = getattr(self, "spk_task", None)
        if task is not None:
            try:
                await asyncio.wait_for(asyncio.shield(task), 2.5)
            except Exception:                                                # noqa: BLE001
                pass
            spk = getattr(self, "spk", None)
            if spk and spk.get("id") and self.now() / 1000 - spk["t"] < 30:
                who = spk["id"]
        return await tools_mod.schedule_request(self.http, text, who)

    def start_tool(self, kind, task, *, trip=None):
        if kind in ("hermes", "search") and any(x["kind"] == kind and x["goal"] == task and not x["done"] for x in self.jobs):
            return                                                          # the model sometimes repeats a tag on the next tick: one run is enough
        st = self.sess.add_task(kind, task)
        j = {"id": st.id, "kind": kind, "goal": task, "refine": [], "rev": 0, "t0": self.now(), "done": False,
             "told": False, "res": "", "cancelled": False, "trip": trip}
        self.jobs.append(j)
        log("TOOL #%d %s started: %r" % (j["id"], kind, task))
        asyncio.ensure_future(self.send(t="tool", id=j["id"], kind=kind, task=task, status="started"))
        self._launch(j)

    def revise_tool(self, jid, text):
        j = next((x for x in self.jobs if x["id"] == jid), None)
        if not j or j["cancelled"]:
            log("REVISE #%s: no such task" % jid)
            self.note_once = "{task #%s does not exist; if the user wants something new, start a new tool}" % jid
            return
        if j["done"]:                                                        # already delivered: follow-up on the same topic
            self.start_tool(j["kind"], j["goal"] + ((" (focus: " + "; ".join(j["refine"]) + ")") if j["refine"] else "") + ". Follow-up: " + text)
            return
        j["rev"] += 1
        if j["kind"] != "hermes":
            j["goal"] = text
        else:
            j["refine"].append(text)
        if j.get("aio"):
            j["aio"].cancel()                                                # abandon the stale run, keep id + context
        log("TOOL #%d REVISED (rev %d): %s" % (jid, j["rev"], self.job_title(j)))
        asyncio.ensure_future(self.send(t="tool", id=jid, kind=j["kind"], task=self.job_title(j), status="revised"))
        self._launch(j)

    def cancel_tool(self, jid):
        j = next((x for x in self.jobs if x["id"] == jid), None)
        if j and not j["done"]:
            j["cancelled"], j["done"], j["told"] = True, True, True
            self.sess.cancel_task(jid)
            if j.get("aio"):
                j["aio"].cancel()
            log("TOOL #%d CANCELLED" % jid)
            asyncio.ensure_future(self.send(t="tool", id=jid, kind=j["kind"], task=self.job_title(j), status="cancelled"))

    def run_tool_call(self, action, arg):
        arg = arg.strip()
        if action == "notes":
            self.notes.handle(arg)
            return
        if action in ("search", "hermes", "ha", "weather", "calendar", "random", "media", "display", "nav", "timer", "clock", "routine", "schedule", "team"):
            if arg or action in ("weather", "calendar"):
                self.start_tool(action, arg or "today")
            return
        if action == "remember" and arg:
            now = self.now() / 1000
            who = self.belief.assess(now)
            kept = presence.hold(self.belief, arg, now, household_fact=not presence.is_personal(arg, known_names()))
            if kept is None:
                log("HELD (identity not established):", who["level"])
                self.loop.call_soon(self.say_held, who["name"] if who["level"] != "conflict" else "", self.gen)
                return
            log("REMEMBERED a fact (%d chars)" % len(kept))                  # the text itself is not written to logs
            self.sess.emit("remembered")
            return
        if action == "forget" and arg:
            result = memory.forget(world_records(), self.belief, self.now() / 1000, arg)
            if result == "several":
                self.note_once = "{several things on file match that, so nothing was deleted: ask which one they mean}"
            log("FORGET:", result)
            return
        m = re.match(r"#?(\d+)\s*(.*)$", arg, re.S)
        if not m:
            return
        if action == "revise" and m.group(2).strip():
            self.revise_tool(int(m.group(1)), m.group(2).strip())
        elif action == "cancel":
            self.cancel_tool(int(m.group(1)))

    async def call_llm(self, prompt, forced, cont=False):
        self.llm_task = asyncio.ensure_future(self.llm(prompt, forced, cont))
        try:
            return await self.llm_task
        except asyncio.CancelledError:
            return None
        finally:
            self.llm_task = None

    async def tick(self):
        if self.question:                                    # the answer belongs to the proactive question, never to the controller
            return
        if self.sess.asleep:
            return                                                      # no STT, no LLM while asleep
        S = CFG["sentinel"]
        now = self.now()
        words = self.stt.drain()
        text = " ".join(words)
        if text and time.monotonic() < self.wake_grace_until and not self.wake_clean:        # the wake phrase itself must not reach the model
            ws = text.split()
            while ws and re.sub(r"[^a-z]", "", ws[0].lower()) in WAKE_TOKENS:
                ws.pop(0)
            if ws:
                self.wake_clean = True
            text, words = " ".join(ws), ws
        if self.notes.dictating():                                       # dictation: no replies, no ambient timeouts, no dismissal phrases
            if text or self.stt.in_utt or self.notes.holding():          # stays open between sentences; 5 min of silence lets it time out (and autosave)
                self.sess.engage("dictation")
            self.user_buf = ""; self.held_n = 0
            return
        if text:
            self.dismiss_buf = (self.dismiss_buf + " " + text)[-160:]
            if tools_mod.routine_owns((self.user_buf + " " + text).strip()):
                self.dismiss_buf = ""                                    # "good night" as a routine is a request, not a goodbye
            elif self.sess.check_dismissal(self.dismiss_buf):
                log("DISMISSED by: %r" % self.dismiss_buf[-60:])
                self.dismiss_buf = ""
                self.interrupt("dismissal")
                await self.dismiss("Okay, I'm here if you need me.")
                return
        if words:
            self.direct_reply = False
            self.last_word_ms = now
            self.user_buf = (self.user_buf + " " + text).strip()
        silent_ms = now - self.last_word_ms
        speaking = self.tts.speaking(now)
        self.stt.boost = 2.2 if speaking else 1.0                       # echo residue guard
        if RESPONDER and self.resp_task is not None and not self.resp_task.done():
            if text:
                self.pol.commit(text, text, "", "silent")                  # input keeps flowing (user_buf above); the reply in progress owns the output
            return
        if self.user_buf and not speaking and not self.stt.in_utt and not self.stt.pending:
            said = self.user_buf
            trip = None
            if navigation_ops.calendar_eta(said) and tools_mod.nav_configured():
                self.event_trip = None
                trip = tools_mod.EventTrip(said)
            elif self.event_trip and time.monotonic() < self.event_trip[1] and self.event_trip[0].answer(said):
                trip, _ = self.event_trip
                self.event_trip = None
            venue_query = tools_mod.public_venue_query(said) if trip is None else None
            if trip or venue_query:
                self.user_buf = ""
                self.direct_reply = True
                self.sess.add_turn("user", said)
                self.notes.capture("user", said)
                self.pol.record_direct(now, text)
                if trip:
                    self.start_tool("calendar_eta", trip.request, trip=trip)
                else:
                    self.start_tool("venue_search", said)
                return
        if (not text and self.user_buf and silent_ms >= CFG["tick_ms"] and not self.stt.in_utt and not self.stt.pending
                and tools_mod.routine_owns(self.user_buf)):
            # a finished "good morning" / "good night": code runs the routine. The tick model must not get to decide (it picks silence for a bare greeting).
            said, self.user_buf = self.user_buf, ""
            log("   (routine request %r: starting @routine)" % said)
            self.sess.add_turn("user", said)
            self.notes.capture("user", said)
            self.pol.commit(said, said, "", "silent")
            self.start_tool("routine", said)
            return
        if (not text and self.user_buf and silent_ms >= CFG["tick_ms"] and not self.stt.in_utt and not self.stt.pending
                and tools_mod.team_owns(self.user_buf)):
            # an explicit delegation phrase: code hands it to the task facade; the tick model never decides to create work
            said, self.user_buf = self.user_buf, ""
            log("   (team delegation request %r: starting @team)" % said[:80])
            self.sess.add_turn("user", said)
            self.notes.capture("user", said)
            self.pol.commit(said, said, "", "silent")
            self.start_tool("team", said)
            return
        if (not text and self.user_buf and silent_ms >= CFG["tick_ms"] and not self.stt.in_utt and not self.stt.pending
                and tools_mod.schedule_utterance(self.user_buf, self.last_final)):
            # a finished scheduling request or the answer to Nina's question ("yes", "make it 4", "no", "undo that"): code handles it.
            # The tick model must not get to decide (it picks silence for a bare "yes", and "Sure." for a request it then drops).
            said, self.user_buf = tools_mod.schedule_utterance(self.user_buf, self.last_final), ""
            log("   (schedule utterance %r: starting @schedule)" % said)
            self.sess.add_turn("user", said)
            self.notes.capture("user", said)
            self.pol.commit(said, said, "", "silent")
            self.start_tool("schedule", said)
            return
        if (not text and self.user_buf and silent_ms >= CFG["tick_ms"] and not self.stt.in_utt and not self.stt.pending
                and tools_mod.media_owns(self.user_buf)):
            # a finished question about requested movies and shows ("is anything stalled?"): a read-only lookup by code. The tick model must not get to decide:
            # it scored that three-word question as not meant for Nina, stayed silent, and the answer was lost.
            said, self.user_buf = self.user_buf, ""
            log("   (media request %r: starting @media)" % said[:80])
            self.sess.add_turn("user", said)
            self.notes.capture("user", said)
            self.pol.commit(said, said, "", "silent")
            self.start_tool("media", said)
            return
        if (not text and self.user_buf and silent_ms >= CFG["tick_ms"] and not self.stt.in_utt and not self.stt.pending
                and tools_mod.claim(self.user_buf, offered=self.route_offer_fresh()) == "weather"):
            # a finished weather question: a read-only lookup by code, the day read from the words. The tick model scored "What's the weather tomorrow?"
            # as silence (p_s 0.56 -> 0.94) and nothing was answered, twice in one evening.
            said, self.user_buf = self.user_buf, ""
            log("   (weather request %r: starting @weather)" % said[:80])
            self.sess.add_turn("user", said)
            self.notes.capture("user", said)
            self.pol.commit(said, said, "", "silent")
            self.run_tool_call("weather", claims.weather_when(said))
            return
        if self.answer_open and text and not is_backchannel(text):
            self.answer_open = False
            self.cont_n = 0
        await self.take_camera_route()
        camera_request = self.camera_request or self.camera_intent(self.user_buf)
        here = proactive.endpoint_name(getattr(self, "display_screen", None), getattr(self, "display_peer", None))
        if camera_request and (camera_request[0] != "who" or identity.enabled(here)):      # no camera to answer "who": let the model reply
            if silent_ms >= CFG["tick_ms"] and not speaking and not self.stt.in_utt and not self.stt.pending:
                kind, argument = camera_request
                self.camera_request = None
                self.user_buf, self.question_due = "", False
                if kind == "who":
                    await self.say_who(here, argument)
                    return
                self.sess.add_turn("user", self.last_final or argument)
                self.start_tool(kind, argument)
                if kind == "frigate" and frigate_vision.choose_tool(argument)["tool"] != "analyze_camera_image":   # clip/history lookups take 10-20 s: say so (as weather and calendar do); a snapshot answers in ~2 s
                    self.speak("Let me look.", final=True)
                    self.set_state("SPEAKING")
                    await self.send(t="assistant", text="Let me look.")
            return
        if self.dashboard_task and self.user_buf and not self.stt.in_utt:
            if not self.dashboard_task.done():
                if text:
                    self.pol.commit(text, text, "", "silent")
                return
            dashboard, self.dashboard_task = self.dashboard_task.result(), None
            reply = tools_mod.dashboard_reply(self.last_final, dashboard)
            if reply and claims.CAL_RE.search(self.last_final):
                reply = ""  # A calendar request also needs its current agenda data.
            forecast = dashboard and not reply and claims.weather_question(self.last_final)
            if reply or forecast:
                said, self.user_buf = self.user_buf, ""
                self.direct_reply = True
                self.answer_open = False
                self.cont_n = self.held_n = 0
                self.sess.add_turn("user", said)
                self.notes.capture("user", said)
                self.pol.commit(text, text, reply, "speech" if reply else "silent")
                if forecast:
                    self.start_tool("dashboard_weather", claims.weather_when(self.last_final))
                else:
                    self.convo_add("user", said)
                    self.convo_add("assistant", reply)
                    self.sess.add_turn("assistant", reply)
                    self.speak(reply, final=True)
                    self.set_state("SPEAKING")
                    await self.send(t="assistant", text=reply)
                return
        events = self.take_results(now, text, silent_ms, speaking)
        if self.direct_reply and not events:
            return
        note_in = self.note_once
        if events:
            note_in = (note_in + " {tell the user the result now, in one or two short spoken sentences}").strip()
        tag = (self.tts.tag(now) + " " + note_in).strip()
        prompt = self.pol.build(now, text, events, tag, self.pending_tag(now), silent_ms)
        gen = self.gen

        def discard():
            for j in events:
                j["told"] = False                                        # result not delivered: offer it again
            self.pol.commit(text, text, "", "silent")

        if events:
            self.llm_task = asyncio.ensure_future(self.say_result(events))
            try:
                r = await self.llm_task
            except asyncio.CancelledError:
                r = None
            finally:
                self.llm_task = None
        else:
            r = await self.call_llm(prompt, False)
        if r is None:
            return discard()
        raw = r["text"].strip()
        p_s = prob_of(r["first_top"], self.sh.sid)
        tool = TOOL_RE.search(raw)
        note = ""
        if tool:
            out = raw[:tool.start()].strip()
            kind = "speech" if out else "silent"
        else:
            kind, out, _ = parse_out(raw, S)
            if events:                                                       # a spoken tool result: keep ALL of it (parse_out's 16-word cap
                out = " ".join(raw.split())                                  # is for tick chunks, and it chopped results mid-sentence)
                kind = "speech" if out else "silent"
            if kind == "delegate":
                kind = "speech" if out else "silent"
            if not events:
                if (kind == "silent" and self.answer_open and not text and self.cont_n < 2
                        and DANGLING.search(self.last_chunk or "")):
                    note = "continue"                                        # never leave a sentence dangling: force the rest (max 2 ticks)
                elif (kind == "silent" and self.held_n and 0 < self.held_n <= 3 and not text and self.user_buf and silent_ms >= CFG["tick_ms"]
                      and not self.stt.in_utt and not self.stt.pending):
                    note = "speak-gate"                                      # a reply was held back mid-utterance and the model has since logged that tick as silence: ask again now the user is done
                    self.held_n += 1
                elif kind == "silent" and p_s < CFG["gate_lo"]:
                    note = "gate-lo"
                elif (kind == "silent" and not text and self.user_buf and p_s < CFG["gate_hi"] and silent_ms >= CFG["tick_ms"]
                      and not self.stt.in_utt and not self.stt.pending):
                    note = "speak-gate"
                elif (kind == "silent" and self.question_due and not text and self.user_buf and silent_ms >= CFG["tick_ms"]
                      and not self.stt.in_utt and not self.stt.pending):
                    note = "speak-gate"                                      # a plain question in an open conversation gets an answer
                elif kind != "silent" and p_s >= CFG["gate_lo"]:
                    kind, out, note = "silent", "", "forced-silence"
        if note == "continue":
            self.cont_n += 1
        if note in ("gate-lo", "speak-gate", "continue"):
            if gen != self.gen:
                return discard()
            r2 = await self.call_llm(prompt, True, cont=(note == "continue"))
            if r2 is None:
                return discard()
            raw = r2["text"].strip()
            tool = TOOL_RE.search(raw)
            if tool:
                out, kind = raw[:tool.start()].strip(), ("speech" if raw[:tool.start()].strip() else "silent")
            else:
                kind, out, _ = parse_out(raw, S)
                if kind == "delegate":
                    kind = "speech"
            r["ms"] += r2["ms"]
        if kind == "speech" and not re.search(r"\w", out):               # a forced 'speech' of pure punctuation is just silence
            kind, out = "silent", ""
        # don't start talking over a user who is still mid-sentence (the model sees partial words): wait for the sentence, except danger
        if (not events and (not speaking or self.dashboard_browser) and self.stt.in_utt and (kind == "speech" or tool) and not DANGER.search(text + " " + self.user_buf)):
            log("   (held back: user still mid-utterance) %r" % (out or raw))
            kind, out, tool, note = "silent", "", None, "held-mid-utterance"
            self.held_n = 1
        if gen != self.gen:                                              # interrupted while thinking: obsolete, never speak it
            log("   (discarded obsolete response: %r)" % raw)
            return discard()
        self.note_once = ""
        log("TICK %5.1fs words=%-30r %s-> %-6s %r%s p_s=%.2f %s %dms" % (
            now / 1000, text[:30], ("+%d result(s) " % len(events)) if events else "", kind.upper(), out,
            (" [@%s %s]" % (tool.group(1), tool.group(2)[:50])) if tool else "", p_s, note, r["ms"]))
        if kind == "speech" or tool:
            self.held_n = 0
            self.question_due = False
        elif note == "speak-gate":
            self.question_due = False                                        # asked once; don't force again every tick
        hist = (out + (" @%s %s" % (tool.group(1), tool.group(2).strip()) if tool else "")).strip()
        self.pol.commit(text, text, hist, "speech" if hist else "silent")
        if tool:
            arg = tool.group(2).strip()
            if tool.group(1) in ("ha", "search", "hermes") and len(arg.split()) < 4:
                # the model sometimes writes a truncated tag ('@ha are the'); the user's own words are the better request
                utter = re.sub(r"^(?:hey,? |okay,? )?(?:nina,? |jarvis,? )?(?:do you know |can you tell me |could you |can you |please |tell me )?(?:if |whether )?", "",
                               (self.user_buf + " " + text).strip(), flags=re.I)
                if len(utter.split()) >= 3:
                    log("   (repaired truncated tool request %r -> %r)" % (arg, utter[:80]))
                    arg = utter
            if tool.group(1) == "ha":
                # a write request must carry the user's own words: if the model's rewrite adds a command word the user never said
                # ("turn off the voice and turn on the test lamp"), use the utterance instead
                utter = (self.user_buf + " " + text).strip()
                cmd = {"on", "off", "and", "then", "open", "close", "lock", "unlock"}
                tools_mod._home["transcript"] = utter                      # for the optional mutation audit
                uw = set(re.findall(r"[a-z]+", utter.lower()))
                if len(utter.split()) >= 3 and (set(re.findall(r"[a-z]+", arg.lower())) & cmd) - uw:
                    log("   (ha request %r adds command words not in the user's words; using %r)" % (arg, utter[:80]))
                    arg = utter
            utter_d = (self.user_buf + " " + text).strip() if text and text not in self.user_buf else self.user_buf     # same de-duplication as user_said below
            owned = tools_mod.claim(utter_d, offered=self.route_offer_fresh()) if RESPONDER else ""
            if tool.group(1) in ("hermes", "search", "ha") and tools_mod.team_owns(utter_d):
                # an explicit delegation phrase ("ask Hermes to ...") is a work order for Paperclip, not a live chat with an agent: the model's own
                # tool pick must not bypass the task system, or the work has no issue, assignee or history
                log("   (team delegation request: @%s replaced by @team)" % tool.group(1))
                self.run_tool_call("team", utter_d)
            elif owned and owned != tool.group(1):
                # the model picked its own tool (it chose @hermes for "show me the route on the kitchen screen"): a request a deterministic tool claims belongs to that tool
                # (display_ops / navigation_ops / calendar / weather / random), and must never go to an agent that could improvise
                log("   (%s request: @%s replaced by @%s)" % (owned, tool.group(1), owned))
                self.run_tool_call(owned, claims.calendar_when(utter_d, tools_mod.agenda_base()) if owned == "calendar" else claims.weather_when(utter_d) if owned == "weather" else utter_d)
            elif owned == "timer":
                self.run_tool_call("timer", utter_d)
            elif owned in ("calendar", "weather"):
                # the right tool, but the day is ours to read from the words: the model once wrote "@calendar today" for a question about another day
                when = claims.calendar_when(utter_d, tools_mod.agenda_base()) if owned == "calendar" else claims.weather_when(utter_d)
                if when != arg.strip().lower():
                    log("   (@%s day corrected: %r -> %r)" % (owned, arg.strip(), when))
                self.run_tool_call(owned, when)
            else:
                self.run_tool_call(tool.group(1), arg)
        if text:
            self.sess.add_turn("user", text)
            self.notes.capture("user", text)
        if kind == "speech" and out:
            self.sess.add_turn("assistant", out)
            self.notes.capture("assistant", out)
        user_said = (self.user_buf + " " + text).strip() if text and text not in self.user_buf else self.user_buf
        if tool and kind != "speech":
            self.user_buf = ""                                              # a silent tool call still used up the request, or every tick re-sends it
        if kind == "speech" and out:
            if tool or not is_filler(out):                                # a filler ('Sure.') that started a tool must still consume the request, or every tick re-sends it
                self.user_buf = ""
            self.answer_open = False if (RESPONDER and not events and not tool and not is_filler(out)) else not re.search(r"[.?!][\"')]*$", out)
            self.last_chunk = out
            if not self.answer_open:
                self.cont_n = 0
            claimed = tools_mod.claim(user_said or "", offered=self.route_offer_fresh()) if (RESPONDER and not events and not tool) else ""
            if claimed in ("display", "nav", "random", "media", "timer", "clock", "routine", "schedule"):
                # show/close the route, distance and travel time, coin/dice: code and a tool answer; the model cannot know and must not guess
                log("   (%s request without a tool tag: starting @%s)" % (claimed, claimed))
                self.user_buf = ""                                          # the direct hand-off in the tick must not start it a second time
                self.start_tool(claimed, user_said)
                return
            if claimed in ("calendar", "weather"):
                # the reply model has neither a calendar nor a forecast, so it used to say so or invent one
                when = claims.calendar_when(user_said, tools_mod.agenda_base()) if claimed == "calendar" else claims.weather_when(user_said)
                log("   (%s question without a tool tag: starting @%s %s)" % (claimed, claimed, when))
                self.start_tool(claimed, when)
                self.speak("Let me check.", final=True)
                self.set_state("SPEAKING")
                await self.send(t="assistant", text="Let me check.")
                return
            if RESPONDER and not events and not tool and not is_filler(out):
                # the tick only DECIDED to speak; the words it produced are not the reply
                self.start_responder(user_said, out, now)
                return
            if events:                                                      # the reply memory must know what the tool said, or a follow-up is answered blind
                for j in events:
                    self.convo_add("user", self.job_title(j))
                self.convo_add("assistant", out)
            self.speak(out)
            self.set_state("SPEAKING")
            await self.send(t="assistant", text=out)
        else:
            if self.sbuf:
                self.flush_speech()                                   # answer finished: speak what is buffered
            if not self.tts.speaking(self.now()):
                self.resp_started = False
            if self.state in ("SPEAKING", "INTERRUPTED") and not self.tts.speaking(self.now()):
                self.set_state("LISTENING")

    async def tick_loop(self):
        T = CFG["tick_ms"] / 1000
        nxt = self.loop.time() + T
        while not self.closed:
            await asyncio.sleep(max(0, nxt - self.loop.time()))
            if self.closed:
                break
            try:
                await self.tick()
            except Exception:                                           # noqa: BLE001  one bad tick must not kill the conversation
                import traceback
                log("TICK ERROR", traceback.format_exc()[-600:])
            nxt = max(nxt + T, self.loop.time())
            busy = self.tts.speaking(self.now()) or bool(self.sbuf)       # assistant activity only: ambient speech must not count
            for tr in self.sess.tick(busy):
                await self.after_transition(tr)
            # speaking state ends when the estimated playback queue drains
            if self.state == "SPEAKING" and not self.tts.speaking(self.now()):
                self.set_state("LISTENING")

    async def duck_watch(self):
        """Duck playback as soon as the user starts talking over it; the keyword/genuine-interruption logic decides the rest."""
        while True:
            await asyncio.sleep(0.1)
            speaking = self.tts.speaking(self.now())
            if speaking and self.stt.in_utt and self.stt.speech_ms >= 260 and not self.duck:
                self.duck = True
                await self.send(t="duck", on=True)
            elif self.duck and (not self.stt.in_utt or not speaking):
                self.duck = False
                await self.send(t="duck", on=False)

    # ------------------------------------------------------------ session lifecycle: Needle (needle_voice/session.py) decides, we act
    def on_session_event(self, e):
        needle_telemetry.write(SESSION_LOG, {**e, "source": "duplex-live"})
        if e["event"] not in ("configured",):
            log("SESSION", e["event"], {k: v for k, v in e.items() if k not in ("event", "ts", "source", "state", "session")})
        asyncio.ensure_future(self.send(t="session_event", **{k: v for k, v in e.items() if k not in ("ts", "t")}))

    async def send_mgr(self):
        c, s = self.sess.cfg, self.sess
        await self.send(t="mgr", state=s.state, wake=c.wake_word if c.wake_enabled else "off", words=WAKE_WORDS,
                        active_timeout=c.active_timeout_s, idle_timeout=c.idle_timeout_s, suspend_ttl=c.suspend_ttl_s,
                        session=s.session.id if s.session else None, tasks=len(s.pending_tasks()))

    async def setup_wake(self):
        self.sync_listen_mode()
        if not self.sess.cfg.wake_enabled or self.phrase_mode:
            return                                                       # no acoustic detector needed
        try:
            self.wake_det = WakeDetector(self.sess.cfg.wake_word, lambda n: asyncio.ensure_future(self._wake_and_greet()), log)
            await self.wake_det.start()
        except Exception as e:                                           # noqa: BLE001
            log("wake service unavailable, staying always-on:", repr(e)[:100])
            self.wake_det = None
            self.sess.configure(wake_enabled=False)
            await self.send(t="log", text="Wake-word service unreachable: always listening instead.")
            await self.send_mgr()

    def reset_session_state(self):
        """Session closed (DORMANT): drop everything scoped to it."""
        for j in self.jobs:
            if j.get("aio"):
                j["aio"].cancel()
        self.jobs = []
        self.reset_conv()
        self.dismiss_buf = ""

    async def notes_autosave(self):
        if self.notes.active():
            msg = await self.notes.autosave("session ended")
            log("NOTES autosave:", msg)
            await self.send(t="log", text=msg)

    async def after_transition(self, t):
        if not t:
            return
        to = t["to"]
        if to in (DORMANT, SUSPENDED):
            await self.notes_autosave()                                   # a recording is never lost when the conversation ends
        if to == DORMANT:
            self.reset_session_state()
        if to in (DORMANT, SUSPENDED):
            self.slept_at = time.monotonic()
            self.stt.reset_utt()
            self.stt.pending = []
            self.dashboard_task = None
            self.user_buf = ""; self.held_n = 0
            self.set_state("LISTENING")
            if self.wake_det:
                try:
                    await self.wake_det.start()                          # fresh detector state: no stale 'hey jarvis' in its buffer
                except Exception as e:                                   # noqa: BLE001
                    log("wake detector restart failed:", repr(e)[:80])
            await self.send(t="earcon", kind="sleep")
        elif to == ACTIVE and t["from"] in (DORMANT, SUSPENDED):
            if not getattr(self, "_keep_stt", False):                     # phrase wake: the utterance is still in flight, keep it
                self.stt.reset_utt()
                self.stt.pending = []
            self.dismiss_buf = ""
            self.wake_grace_until, self.wake_clean = time.monotonic() + 4.0, False
            self.set_state("LISTENING")
            self.start_face_match()
            await self.send(t="earcon", kind="wake")
        self.sync_listen_mode()
        await self.send_mgr()

    async def _wake_and_greet(self):
        was_asleep = self.sess.asleep
        await self.activate("wake_word")
        if was_asleep and not self.sess.asleep:
            await self.greet()

    def notes_utterance(self, text):
        """One finished utterance (spoken or typed): a dictation/notes command, or a sentence of the dictation in progress."""
        if notes_tool.enabled() and text.strip():
            cmd = notes_tool.voice_command(text, self.notes.active())
            if cmd:
                asyncio.ensure_future(self.notes_command(cmd))
            elif self.notes.dictating():
                self.notes.dictate(text)

    async def notes_command(self, cmd):
        """Spoken dictation/notes commands (notes_tool.voice_command): decided by code so they never depend on the model."""
        kind = cmd[0]
        if kind == "start":
            if self.notes.active():
                return
            self.notes.begin_dictation(cmd[1], cmd[2])
            msg = "Okay, I'm listening. Say write that down when you're done."
        elif kind == "finish":
            self.notes.finish_dictation(cmd[1])
            msg = "Okay, writing that down."
        elif kind == "cancel":
            self.notes.handle("cancel")
            msg = "Okay, I threw those notes away."
        else:
            msg = "I'm not taking notes right now. Say take notes, or write down the following, and I'll start."
        if self.state == "SPEAKING":
            self.interrupt("notes command")
        self.speak(msg, final=True)
        self.set_state("SPEAKING")
        await self.send(t="assistant", text=msg)

    def screen_name(self):
        return proactive.endpoint_name(getattr(self, "display_screen", None), getattr(self, "display_peer", None)) or ""

    def start_face_match(self):
        """On an opted-in screen, look at that screen's camera while the voice is being labelled. One at a time."""
        endpoint = proactive.endpoint_name(getattr(self, "display_screen", None), getattr(self, "display_peer", None))
        task = getattr(self, "face_task", None)
        if identity.enabled(endpoint) and (task is None or task.done()):
            self.face_task = asyncio.ensure_future(self.face_match(endpoint))

    async def face_match(self, endpoint):
        t0, belief = time.perf_counter(), self.belief
        faces = await identity.look(endpoint)
        seen = [f for f in faces or [] if f]
        belief.enter(endpoint, self.now() / 1000, True)
        belief.occupants(faces, self.now() / 1000)                          # one face is evidence; several are just company
        self.keep_released()
        log("FACE %s: %s faces, %d matched, %.0f ms" % (endpoint, "no result" if faces is None else len(faces), len(seen),
                                                        (time.perf_counter() - t0) * 1000))

    async def who_is_here(self, wait_s=0.6):
        """The line for the reply model, after giving voice and camera a short chance to finish."""
        pending = {t for t in (getattr(self, "spk_task", None), getattr(self, "face_task", None)) if t is not None and not t.done()}
        if pending:
            await asyncio.wait(pending, timeout=wait_s)                    # asyncio.wait never cancels the work
        now = self.now() / 1000
        a = self.belief.assess(now)
        log("IDENTITY %s %.2f from %s" % (a["level"], a["score"], "+".join(s for s, _ in a["sources"]) or "-"))   # no names in logs
        return self.belief.note(now)

    def recall(self):
        """(facts the reply may use, note about withheld ones). Drops history that held someone else's personal facts."""
        now, records = self.now() / 1000, world_records()
        person, a = memory.established(self.belief, now), self.belief.assess(now)
        if self.told:
            owner, conversation = self.told
            if (self.belief.interaction != conversation or self.belief.crowded(now) or a["level"] == "conflict"
                    or a["name"] and self.belief.person(a["name"])[1] != owner):
                self.convo, self.told = [], None
        facts = memory.facts_for(records, person)
        if person and facts != memory.facts_for(records):
            self.told = (person, self.belief.interaction)
        return facts, memory.locked_note(memory.locked(records, self.belief, now))

    def say_held(self, name, gen):
        """Tell them a personal fact was not saved to their memory yet, and ask who they are."""
        if gen != self.gen:
            return
        if self.held_asked_at is not None and self.now() - self.held_asked_at < 60_000:
            return                                                       # once is enough: repeating it talks over the person's answer
        self.held_asked_at = self.now()
        text = "I'll hold on to that until I'm sure who you are." + (" Are you %s?" % name if name else "")
        self.speak(text, final=True)
        self.set_state("SPEAKING")
        self.convo_add("assistant", text)
        asyncio.ensure_future(self.send(t="assistant", text=text))

    def keep_released(self):
        """Facts held for this interaction become long-term once the person is established."""
        new = presence.release(self.belief, self.now() / 1000)
        if new:
            log("REMEMBERED %d held fact(s): identity now established" % len(new))

    async def say_who(self, endpoint, asked):
        """"Who is it?" from this screen's camera. Says only what the camera (and, as a hint, the voice) matched."""
        gen, task = self.gen, getattr(self, "spk_task", None)
        said = self.last_final or asked
        if task is not None and not task.done():
            await asyncio.wait({task}, timeout=1.0)
        faces = await identity.look(endpoint)
        if gen != self.gen:                                                  # interrupted while looking
            return
        faces = None if faces is None else [f[0] if f and f[1] == "face" else None for f in faces]   # say only confirmed matches
        spk = getattr(self, "spk", None)
        voice = spk.get("name", "") if spk and self.now() / 1000 - spk["t"] < 30 else ""
        reply = questions.who_answer(faces, voice, about_self=bool(re.search(r"\b(i|am i|me)\b", asked.lower().replace("tell me", ""))))
        log("WHO %s: %s faces" % (endpoint, "no result" if faces is None else len(faces)))          # no names in logs
        self.direct_reply = True
        self.sess.add_turn("user", said)
        self.sess.add_turn("assistant", reply)
        self.convo_add("user", said)
        self.convo_add("assistant", reply)
        self.pol.commit("", "", reply, "speech")
        self.speak(reply, final=True)
        self.set_state("SPEAKING")
        await self.send(t="assistant", text=reply)

    async def label_speaker(self, uid, audio):
        """Who said utterance `uid`? Evidence for the transcript label and the reply prompt only (no routing, no permissions)."""
        sp = getattr(self.sh, "speaker", None)
        self.spk, belief = None, self.belief                                # the previous utterance's speaker never answers for this one
        if sp is None or not sp.enabled():
            return
        r = await sp.identify((np.clip(audio, -1, 1) * 32767).astype(np.int16).tobytes())
        if not r or not r.get("profiles") or r["status"] == "insufficient_audio":
            return
        log("SPEAKER utt %d: %s score=%.2f margin=%.2f" % (uid, r["status"], r["score"], r["margin"]))          # no names in logs
        if r["status"] == "identified" and r.get("speaker_id"):
            self.spk = {"id": r["speaker_id"], "name": r.get("name") or "", "t": self.now() / 1000}
            belief.observe("voice", r.get("name") or "", self.now() / 1000)
            self.keep_released()
        await self.send(t="speaker", id=uid, status=r["status"], name=r.get("name"), score=r["score"], margin=r["margin"])

    async def greet(self):
        """Spoken acknowledgement after the wake chime (WAKE_GREETING: '|'-separated variants, empty = chime only)."""
        opts = [g.strip() for g in WAKE_GREETINGS.split("|") if g.strip()]
        if not opts:
            return
        await asyncio.sleep(0.5)                                              # let the two-tone earcon finish first
        if self.sess.asleep or self.stt.pending or self.user_buf:             # went back to sleep, or the user already started talking
            return
        g = random.choice(opts)
        self.speak(g, final=True)
        await self.send(t="assistant", text=g)

    async def activate(self, source):
        if self.sess.state == ACTIVE:
            self.sess.engage(source)
            return
        if source == "wake_word" and time.monotonic() - self.slept_at < 2.0 and self.sess.asleep:
            log("ignoring wake detection right after sleeping (stale detector state)")
            return
        self._keep_stt = source == "wake_phrase"
        try:
            await self.after_transition(self.sess.wake(source))
        finally:
            self._keep_stt = False

    async def dismiss(self, farewell=None):
        if self.sess.asleep or not self.sess.cfg.wake_enabled:
            return
        if farewell:
            self.resp_started = False
            self.speak(farewell, final=True)
            await self.send(t="assistant", text=farewell)
        await self.after_transition(self.sess.dismiss("spoken" if farewell else "button"))

    async def set_cfg(self, m):
        kw = {}
        for src, dst in (("active_timeout", "active_timeout_s"), ("idle_timeout", "idle_timeout_s"), ("suspend_ttl", "suspend_ttl_s"), ("timeout", "active_timeout_s")):
            if src in m:
                kw[dst] = max(0.0, float(m[src]))
        if "wake" in m:
            w = m["wake"]
            if w == "off":
                kw["wake_enabled"] = False
            elif w in WAKE_WORDS:
                kw.update(wake_enabled=True, wake_word=w)
        old = (self.sess.cfg.wake_enabled, self.sess.cfg.wake_word)
        self.sess.configure(**kw)
        new = (self.sess.cfg.wake_enabled, self.sess.cfg.wake_word)
        if new != old:
            if self.wake_det:
                await self.wake_det.stop()
                self.wake_det = None
            if new[0]:
                await self.setup_wake()
            await self.after_transition({"from": ACTIVE, "to": self.sess.state}) if self.sess.state == DORMANT else None
        log("config:", self.sess.cfg)
        self.sync_listen_mode()
        await self.send_mgr()

    @property
    def phrase_mode(self):
        return self.sess.cfg.wake_enabled and self.sess.cfg.wake_word in PHRASE_WAKE

    def sync_listen_mode(self):
        self.stt.listen_only = self.sess.asleep and self.phrase_mode

    def mic_diag(self, pcm):
        """While asleep, log once per 5 s whether audio is arriving and how loud, so 'it doesn't hear me' is diagnosable."""
        import numpy as np
        a = np.frombuffer(pcm, np.int16)
        d = self.__dict__.setdefault("_diag", {"n": 0, "peak": 0, "t": time.monotonic()})
        d["n"] += 1
        d["peak"] = max(d["peak"], int(np.abs(a).max()) if len(a) else 0)
        if time.monotonic() - d["t"] > 5:
            log("asleep: mic frames=%d peak=%d/32768 (say '%s')" % (d["n"], d["peak"], self.sess.cfg.wake_word.replace("_", " ")))
            d.update(n=0, peak=0, t=time.monotonic())

    async def run(self):
        await self.setup_wake()
        self.tasks = [asyncio.ensure_future(c) for c in (self.stt.run(), self.tick_loop(), self.duck_watch())]
        await self.send(t="hello", sr=self.sh.sample_rate, tick_ms=CFG["tick_ms"], stt=CFG["stt_model"],
                        tts=self.sh.tts_engine.kind, voices=self.sh.tts_engine.voices, voice=self.voice, sens=self.stt.sens,
                        tts_note=self.sh.tts_engine.note)
        await self.send_mgr()
        if tools_mod._timer_ringing:
            await self.send(t="timer_alarm", active=True)
        try:
            async for msg in self.ws:
                if msg.type == web.WSMsgType.BINARY:
                    if self.question:                                # deaf while asking (her own voice), then feed the answer
                        if self.question["listening"]:
                            self.stt.feed(msg.data)
                    elif self.sess.asleep:
                        if self.phrase_mode:
                            self.stt.feed(msg.data)                  # phrase wake word: recogniser in listen-only mode
                        elif self.wake_det:
                            self.wake_det.feed(msg.data)             # asleep: audio only reaches the wake-word detector
                        self.mic_diag(msg.data)
                    else:
                        self.stt.feed(msg.data)
                elif msg.type == web.WSMsgType.TEXT:
                    m = json.loads(msg.data)
                    if m.get("t") == "stop":
                        self.answer_question("cancelled")
                        self.interrupt("stop button")
                    elif m.get("t") == "timer_alarm_stop":
                        await tools_mod.timer_request(self.http, "stop the timer")
                    elif m.get("t") == "sens":
                        self.stt.sens = max(0.0, min(0.9, float(m.get("v", 0))))
                        log("distant-voice filter set to", self.stt.sens)
                    elif m.get("t") == "voice" and m.get("name") in self.sh.tts_engine.voices:
                        self.voice = m["name"]
                    elif m.get("t") == "cfg":
                        await self.set_cfg(m)
                    elif m.get("t") == "wake":
                        await self.activate("tap")
                    elif m.get("t") == "sleep":
                        await self.dismiss()
                    elif m.get("t") == "text" and m.get("text", "").strip():       # typed input: same path as recognised speech
                        self.dashboard_task = None
                        if not self.typed_last:                                         # typed words: never borrow the last speaker
                            self.belief, self.typed_last = presence.Belief(known_names(), world_records()), True
                            if self.told:
                                self.convo, self.told = [], None
                            self.belief.continuity = None                               # typing says nothing about who is at a screen
                        self.spk = self.spk_task = self.face_task = None
                        await self.activate("typed")
                        self.belief.screen = self.screen_name()
                        self.belief.heard(m["text"], self.now() / 1000)
                        self.camera_request = self.camera_intent(m["text"])
                        self.route_camera(m["text"])
                        self.stt.pending += m["text"].split()
                        self.notes_utterance(m["text"])
                        await self.send(t="stt", kind="final", text=m["text"])
                    elif m.get("t") == "reset":
                        self.interrupt("reset")
                        self.reset_conv()
                        await self.send(t="log", text="conversation reset")
        finally:
            try:
                await self.notes_autosave()                                # a recording is saved even if the browser just disconnects
            except Exception as e:                                         # noqa: BLE001
                log("notes autosave failed:", repr(e)[:100])
            self.closed = True
            self.answer_question("unavailable", reason="disconnected")
            if self.wake_det:
                await self.wake_det.stop()
            for t in self.tasks:
                t.cancel()
            self.interrupt("disconnect")


DISCONNECTS = status_mod.Disconnects()


async def ws_handler(request):
    ws = web.WebSocketResponse(max_msg_size=1 << 20, heartbeat=20)
    await ws.prepare(request)
    log("client connected", request.remote, request.headers.get("User-Agent", "")[:80])
    connected_at = time.monotonic()
    session = Session(ws, request.app["shared"], request.app["http"])
    session.display_peer = request.remote
    user = auth.current_user(request)
    session.display_screen = route_screen.declared_screen(request.headers) if user and user["role"] == "service" else None
    session.dashboard_browser = route_screen.target(session.display_peer, screen=session.display_screen)
    tools_mod._timer_listeners.add(session.send)
    activity.register(session)
    endpoint_id = proactive.endpoint_name(session.display_screen, session.display_peer)
    proactive.DISPATCHER.register(endpoint_id, session)
    try:
        await session.run()
    finally:
        tools_mod._timer_listeners.discard(session.send)
        activity.unregister(session)
        proactive.DISPATCHER.unregister(endpoint_id, session)
    DISCONNECTS.record(endpoint_id, time.monotonic() - connected_at)
    log("client disconnected", request.remote, "after %.0fs" % (time.monotonic() - connected_at))
    return ws


def _may_dispatch(request):
    user = auth.current_user(request)
    return bool(user and user["role"] in ("service", "admin", "proactive"))


async def api_proactive_announce(request):
    if not _may_dispatch(request):
        return web.json_response({"error": "service or admin only"}, status=403)
    try:
        body = await request.json()
    except Exception:                                                # noqa: BLE001
        body = None
    status, reply = await proactive.DISPATCHER.announce(body)
    return web.json_response(reply, status=status)


async def api_proactive_ask(request):
    if not _may_dispatch(request):
        return web.json_response({"error": "service or admin only"}, status=403)
    try:
        body = await request.json()
    except Exception:                                                # noqa: BLE001
        body = None
    status, reply = await proactive.DISPATCHER.ask(body)
    return web.json_response(reply, status=status)


async def api_proactive_endpoints(request):
    if not _may_dispatch(request):
        return web.json_response({"error": "service or admin only"}, status=403)
    return web.json_response({"enabled": proactive.enabled(), "endpoints": sorted(proactive.DISPATCHER.endpoints)})


_status_cache = {"at": 0.0, "body": None}


async def api_status(request):
    """Health summary for the dashboard (service/admin/proactive token). Probes are cached 30 s, so polling stays cheap."""
    if not _may_dispatch(request):
        return web.json_response({"error": "service or admin only"}, status=403)
    if time.monotonic() - _status_cache["at"] > 30 or not _status_cache["body"]:
        http = request.app["http"]
        names = sorted(set(vision.camera_map()))
        oks = await asyncio.gather(*[vision.probe(n) for n in names], return_exceptions=True)
        cams = {n: (ok if isinstance(ok, bool) else False) for n, ok in zip(names, oks)}
        model = await vision.model_up(http) if vision.configured() else None
        expected = {v for v in json.loads(os.environ.get("NINA_ENDPOINT_NAMES", "{}") or "{}").values()}
        _status_cache.update(at=time.monotonic(), body=status_mod.build(expected, set(proactive.DISPATCHER.endpoints), cams, model,
                                                                     DISCONNECTS, vision.LAST))
    return web.json_response(_status_cache["body"])


async def api_config(request):
    """Everything the page needs to fill its dropdowns BEFORE a conversation is started (the WebSocket hello only exists after Start)."""
    sh = request.app["shared"]
    wake = os.environ.get("WAKE", "hey_nina")
    return web.json_response({
        "tts": sh.tts_engine.kind, "tts_note": sh.tts_engine.note, "voices": sh.tts_engine.voices, "voice": sh.tts_engine.default_voice,
        "wake_words": WAKE_WORDS, "wake": wake, "active_timeout": float(os.environ.get("TIMEOUT", "25")),
        "idle_timeout": float(os.environ.get("IDLE_TIMEOUT", "20")), "suspend_ttl": float(os.environ.get("SUSPEND_TTL", "300")),
        "sens": float(os.environ.get("SENS", "0.4")), "stt": CFG["stt_model"]})


SAMPLE_TEXT = "Hello there, nice to meet you."
_samples = {}


async def api_voice_sample(request):
    """WAV of a fixed phrase in the requested voice (cached). Runs on the TTS pool so it queues behind live speech."""
    sh = request.app["shared"]
    voice = request.query.get("voice", "")
    if voice not in sh.tts_engine.voices:
        return web.Response(status=404, text="unknown voice")
    if voice not in _samples:
        def synth():
            return b"".join(sh.tts_engine.synth(SAMPLE_TEXT, voice))
        pcm = await asyncio.get_running_loop().run_in_executor(sh.tts_pool, synth)
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(sh.sample_rate); w.writeframes(pcm)
        _samples[voice] = buf.getvalue()
    return web.Response(body=_samples[voice], content_type="audio/wav", headers={"Cache-Control": "max-age=86400"})


async def index(request):
    return web.FileResponse(os.path.join(HERE, "static", "index.html"))


async def on_startup(app):
    app["shared"] = Shared()
    app["http"] = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=60))


def main():
    app = web.Application(client_max_size=20 * 1024 * 1024, middlewares=[auth.middleware])      # enrollment clips are uploaded as raw PCM
    app.on_startup.append(on_startup)
    app.router.add_get("/", index)
    app.router.add_get("/favicon.ico", lambda r: web.FileResponse(os.path.join(HERE, "static", "favicon.ico")))
    app.router.add_static("/icons", os.path.join(HERE, "static", "icons"))
    app.router.add_get("/api/config", api_config)
    app.router.add_post("/api/proactive/announce", api_proactive_announce)
    app.router.add_post("/api/proactive/ask", api_proactive_ask)
    app.router.add_get("/api/proactive/endpoints", api_proactive_endpoints)
    app.router.add_get("/api/status", api_status)
    app.router.add_get("/api/voice_sample", api_voice_sample)
    auth.LOG = log                                                  # login/logout/password events go to the server log (no secrets)
    auth.add_routes(app)
    import kiosk                                                   # signed-link route viewer for the kitchen kiosk, own plain-http listener (opt-in: KIOSK_PORT)

    async def kiosk_phone():                                       # the viewer's Send-to-phone button
        return await tools_mod.kiosk_phone(app["http"])

    async def kiosk_close():                                       # the viewer's Close button = "close the map"
        return await tools_mod.kiosk_close(app["http"])
    async def kiosk_timer_stop(timer_id):
        return await tools_mod.kiosk_timer_stop(app["http"], timer_id)

    kiosk.attach(app, kiosk.Hooks(document=lambda: tools_mod.route_store().to_document(), on_close=kiosk_close if tools_mod.KIOSK_TARGETS else None,
                                    on_phone=kiosk_phone if (tools_mod.PHONE_NOTIFY and tools_mod.nav_configured()) else None,
                                    agenda=tools_mod.agenda_doc, on_timer_stop=kiosk_timer_stop))
    try:
        from speaker_id import web as speaker_web                  # enrollment routes; optional, the voice server runs without it
        speaker_web.add_routes(app)
    except Exception as e:                                          # noqa: BLE001
        log("speaker enrollment routes unavailable:", repr(e)[:100])
    try:
        import setup_wizard.web as setup_web                        # post-install configuration wizard (/setup, admin only)
        setup_web.add_routes(app)
    except Exception as e:                                          # noqa: BLE001
        log("setup wizard unavailable:", repr(e)[:100])
    activity.add_routes(app)                                       # /api/activity: busy-vs-asleep counts, used by the auto-deploy timer
    app.router.add_get("/ws", ws_handler)
    ctx = None
    cert, key = os.path.join(HERE, "cert.pem"), os.path.join(HERE, "key.pem")
    if os.path.exists(cert):
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(cert, key)
    log("serving %s on port %d" % ("https" if ctx else "http", CFG["port"]))
    web.run_app(app, host="0.0.0.0", port=CFG["port"], ssl_context=ctx, print=None)


if __name__ == "__main__":
    main()
