// Author: Codex
// Run with gjs -m kiosk-host/test-network.js
import {sample, display, latency} from './common/kiosk-stats@homelab/network.js';

function check(condition) {
    if (!condition)
        throw Error('Unexpected network reading');
}
const routes = 'Iface\nwlan0 00000000 0100000A 0003 0 0 600 00000000';
const dev = 'wlan0: 3000000 0 0 0 0 0 0 0 750000 0';
const now = sample(routes, dev, 'wlan0: 0000 49. -61. -256', 3000000);
const prev = {...now, rx: 0, tx: 0, time: 0};
check(now.gateway === '10.0.0.1');
check(display(now, prev, [2, 1, 200])[0] === 'Wi-Fi -61 dBm  2 ms  ↓8.0 ↑2.0 Mbps');
check(display(now, prev, [null, 5])[1] === 1);
check(display(now, prev, [null, null])[1] === 2);
check(display(now, prev, [150])[1] === 2);
check(display({...now, signal: -71}, prev, [2])[1] === 1);
check(display(now, {...prev, rx: 4000000}, [2])[0].includes('↓–'));
check(display(sample('', dev, '', 0), now, [])[0] === 'Offline');
const wired = sample(routes + '\neth0 00000000 0100000A 0003 0 0 10 00000000',
    dev.replace('wlan0', 'eth0'), '', 5000000);
check(display(wired, now, [0.2])[0] === 'LAN  <1 ms  ↓– ↑– Mbps');
check(latency('64 bytes time=0.234 ms') === 0.234 && latency('') === null);
print('Network checks passed');
