// Author: Salil | Contributors: Codex | Network indicator by Codex
import GLib from 'gi://GLib';
import Gio from 'gi://Gio';
import GObject from 'gi://GObject';
import St from 'gi://St';
import Clutter from 'gi://Clutter';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import * as PanelMenu from 'resource:///org/gnome/shell/ui/panelMenu.js';

import {sample, latency, display} from './network.js';

const INTERVAL_S = 3;
const WARN = 85;
const CRIT = 95;
const DISK_PATH = '/';

const decoder = new TextDecoder();

function readText(path) {
    const [ok, bytes] = Gio.File.new_for_path(path).load_contents(null);
    return ok ? decoder.decode(bytes) : '';
}

const Indicator = GObject.registerClass(
class KioskStatsIndicator extends PanelMenu.Button {
    _init() {
        super._init(0.0, 'Kiosk stats', true);
        this._label = new St.Label({text: 'CPU --', y_align: Clutter.ActorAlign.CENTER});
        this._net = new St.Label({y_align: Clutter.ActorAlign.CENTER});
        const box = new St.BoxLayout();
        box.add_child(this._label);
        box.add_child(this._net);
        this.add_child(box);
        this._last = null;
        this._probes = [];
        this._next = 0;
        this._prev = null;
        this._update();
        this._timer = GLib.timeout_add_seconds(GLib.PRIORITY_DEFAULT, INTERVAL_S, () => {
            this._update();
            return GLib.SOURCE_CONTINUE;
        });
    }

    _cpu() {
        const f = readText('/proc/stat').split('\n')[0].trim().split(/\s+/).slice(1).map(Number);
        const idle = f[3] + (f[4] || 0);
        const total = f.reduce((a, b) => a + b, 0);
        let pct = 0;
        if (this._prev && total > this._prev.total)
            pct = 100 * (1 - (idle - this._prev.idle) / (total - this._prev.total));
        this._prev = {idle, total};
        return Math.max(0, Math.min(100, Math.round(pct)));
    }

    _mem() {
        const m = {};
        for (const line of readText('/proc/meminfo').split('\n')) {
            const [k, v] = line.split(':');
            if (v)
                m[k] = parseInt(v, 10);   // kB
        }
        const used = m.MemTotal - m.MemAvailable;
        return {used: used / 1048576, total: m.MemTotal / 1048576, pct: Math.round(100 * used / m.MemTotal)};
    }

    _disk() {
        const info = Gio.File.new_for_path(DISK_PATH).query_filesystem_info('filesystem::size,filesystem::free', null);
        const size = info.get_attribute_uint64('filesystem::size');
        const free = info.get_attribute_uint64('filesystem::free');
        return size ? Math.round(100 * (size - free) / size) : 0;
    }

    _network() {
        const current = sample(readText('/proc/net/route'), readText('/proc/net/dev'),
            readText('/proc/net/wireless'), GLib.get_monotonic_time());
        if (current?.iface !== this._last?.iface || current?.gateway !== this._last?.gateway) {
            this._probes = [];
            this._last = null;
            this._next = 0;
        }
        const [text, level] = display(current, this._last, this._probes);
        this._last = current;
        this._net.set_text('   ' + text);
        this._net.set_style(['color: #72dba5;', 'color: #ffb454;', 'color: #ff6666;'][level]);
        if (current && current.time >= this._next && !this._pending) {
            this._next = current.time + 6000000;
            this._probe(current.gateway, this._probes);
        }
    }

    async _probe(gateway, probes) {
        this._pending = true;
        try {
            const launcher = new Gio.SubprocessLauncher({flags:
                Gio.SubprocessFlags.STDOUT_PIPE | Gio.SubprocessFlags.STDERR_SILENCE});
            launcher.setenv('LC_ALL', 'C', true);
            const ping = launcher.spawnv(['/usr/bin/ping', '-n', '-c', '1', '-W', '1', gateway]);
            const output = await new Promise((resolve, reject) => {
                ping.communicate_utf8_async(null, null, (proc, result) => {
                    try {
                        resolve(proc.communicate_utf8_finish(result)[1]);
                    } catch (error) {
                        reject(error);
                    }
                });
            });
            probes.push(latency(output));
            if (probes.length > 5)
                probes.shift();
        } catch {
            // A missing ping utility must not break the traffic counters.
            probes.length = 0;
        } finally {
            this._pending = false;
        }
    }

    _update() {
        try {
            const cpu = this._cpu();
            const mem = this._mem();
            const disk = this._disk();
            this._label.set_text(`CPU ${cpu}%  RAM ${mem.used.toFixed(1)}/${Math.round(mem.total)}G  Disk ${disk}%`);
            const worst = Math.max(cpu, mem.pct, disk);
            this._label.set_style(worst >= CRIT ? 'color: #ff5555;' : worst >= WARN ? 'color: #ffb454;' : null);
        } catch (e) {
            this._label.set_text('stats n/a');
        }
        try {
            this._network();
        } catch {
            this._net.set_text('   Net n/a');
        }
    }

    destroy() {
        if (this._timer) {
            GLib.source_remove(this._timer);
            this._timer = null;
        }
        super.destroy();
    }
});

export default class KioskStatsExtension extends Extension {
    enable() {
        this._indicator = new Indicator();
        Main.panel.addToStatusArea(this.uuid, this._indicator, 0, 'right');
    }

    disable() {
        this._indicator?.destroy();
        this._indicator = null;
    }
}
