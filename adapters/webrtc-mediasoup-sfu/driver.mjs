// The peer role also runs the SFU, beside its own browser.
import { spawn } from 'node:child_process';
import { join } from 'node:path';
import { drive } from '../chromium/driver.mjs';

const here = import.meta.dirname;

await drive(({ bundle }) => ({ page: bundle }), async ({ call, config, fail }) => {
	if (config.role === 'peer') {
		// Stdout carries the captured frames.
		const sfu = spawn('node', [join(here, 'sfu.mjs'), '--control-dir', config.control_dir, '--local-ip', config.local_ip], { stdio: ['ignore', 2, 2] });
		sfu.on('error', fail).on('exit', (code) => code !== 0 && fail(Error(`SFU exited ${code}`)));
	}
	return call('run', config);
});
