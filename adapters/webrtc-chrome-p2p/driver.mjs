import { join } from 'node:path';
import { drive } from '../chromium/driver.mjs';

await drive(() => ({ page: join(import.meta.dirname, 'peer.js') }), ({ call, config }) => call('run', config));
