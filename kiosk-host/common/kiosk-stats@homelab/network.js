// Author: Codex
// Pure parsing and display logic, shared by GNOME Shell and the GJS tests.
export function sample(routes, devices, wireless, time) {
    const route = routes.trim().split('\n').slice(1)
        .map(line => line.trim().split(/\s+/))
        .filter(r => r[1] === '00000000' && r[7] === '00000000' &&
            (parseInt(r[3], 16) & 3) === 3 && /^[0-9a-f]{8}$/i.test(r[2]))
        .sort((a, b) => Number(a[6]) - Number(b[6]))[0];
    if (!route)
        return null;
    const iface = route[0];
    const gateway = route[2].match(/../g).reverse().map(x => parseInt(x, 16)).join('.');
    const fields = text => text.split('\n').find(l => l.trim().startsWith(iface + ':'))
        ?.split(':')[1].trim().split(/\s+/);
    const data = fields(devices);
    if (!data || data.length < 9)
        return null;
    const signal = Number(fields(wireless)?.[2]);
    return {iface, gateway, time, rx: Number(data[0]), tx: Number(data[8]),
        signal: signal < 0 && signal > -127 ? signal : null};
}

export function latency(output) {
    const match = output.match(/time[=<]([\d.]+)\s*ms/);
    return match ? Number(match[1]) : null;
}

export function display(current, previous, probes) {
    if (!current)
        return ['Offline', 2];
    const {iface, signal, time} = current;
    const wifi = signal !== null || iface.startsWith('wl');
    const link = wifi ? 'Wi-Fi' : 'LAN';
    const strength = signal === null ? '' : ' ' + signal + ' dBm';
    const rate = key => {
        if (!previous || previous.iface !== iface || time <= previous.time || current[key] < previous[key])
            return '–';
        const mbps = (current[key] - previous[key]) * 8 / (time - previous.time); // microseconds
        return mbps.toFixed(mbps < 10 ? 1 : 0);
    };
    const replies = probes.filter(ms => ms !== null).sort((a, b) => a - b);
    const missed = probes.length - replies.length;
    const mid = Math.floor(replies.length / 2);
    const ms = replies.length ? Math.round((replies[mid] + replies[(replies.length - 1) >> 1]) / 2) : null;
    const delay = ms === null ? (missed ? 'No reply' : '–') : (ms ? ms + ' ms' : '<1 ms');
    const loss = missed && replies.length ? '  ' + missed + '/' + probes.length + ' lost' : '';
    const level = missed >= 2 || ms >= 150 || signal <= -80 ? 2 :
        missed || ms >= 50 || signal <= -70 ? 1 : 0;
    return [link + strength + '  ' + delay + loss + '  ↓' + rate('rx') + ' ↑' + rate('tx') + ' Mbps', level];
}
