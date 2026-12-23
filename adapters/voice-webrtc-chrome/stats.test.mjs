import assert from 'node:assert/strict';
import test from 'node:test';
import { playoutDelays, sample, selected, settled } from './stats.mjs';

const report = (...rows) => new Map(rows.map((row) => [row.id, row]));
const transport = { id: 't', type: 'transport', selectedCandidatePairId: 'p' };
const pair = { id: 'p', localCandidateId: 'l', remoteCandidateId: 'r' };
const host = (id, address, port, extra) => ({ id, address, port, protocol: 'udp', candidateType: 'host', ...extra });

test('the selected pair names the bound socket behind a mapped address', () => {
	const local = host('l', '1.2.3.4', 9, { candidateType: 'prflx', relatedAddress: '10.231.0.1', relatedPort: 7 });
	assert.deepEqual(selected(report(transport, pair, local, host('r', '10.231.0.2', 8))), {
		local: '10.231.0.1:7', remote: '10.231.0.2:8', local_type: 'prflx', remote_type: 'host',
	});
	assert.equal(selected(report(transport, pair, local, host('r', '', 0))).remote, null);
	assert.equal(selected(report({ id: 't', type: 'transport' })), undefined);
	assert.throws(() => selected(report(transport, pair, local, host('r', '10.231.0.2', 8, { protocol: 'tcp' }))), /UDP/);
});

// One 100 ms poll per wait, in ms.
const trace = (waits, target) => {
	const total = { jitterBufferDelay: 0, jitterBufferTargetDelay: 0, jitterBufferEmittedCount: 0 };
	return [{}, ...[0, ...waits].map((wait) => {
		total.jitterBufferEmittedCount += 4800;
		total.jitterBufferDelay += (4800 * wait) / 1000;
		total.jitterBufferTargetDelay += (4800 * target) / 1000;
		return { received: { ...total } };
	})];
};

test('playout delay is per interval, not a lifetime mean', () => {
	assert.deepEqual(playoutDelays(trace([20, 80, 20], 20)).map(Math.round), [20, 80, 20]);
});

test('playout settles once a full second runs at its target', () => {
	assert.equal(settled(trace(Array(5).fill(750), 750)), false);
	assert.equal(settled(trace(Array(12).fill(750), 750)), true);
	assert.equal(settled(trace(Array(12).fill(400), 750)), false);
});

test('a sample keeps both directions and skips absent counters', () => {
	const stats = report({ id: 'a', type: 'outbound-rtp', bytesSent: 5 }, { id: 'b', type: 'inbound-rtp', packetsLost: 1 }, transport);
	assert.deepEqual(sample(stats), { sent: { bytesSent: 5 }, received: { packetsLost: 1 } });
});
