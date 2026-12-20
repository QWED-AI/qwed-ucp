'use strict';
/**
 * Checkouts as UCP 2026-08-25 defines them (#77): the reading context.
 * The per-case verdicts shared with the Python guards are in
 * tests/fixtures/basis_parity*.json (asserted in test.js).
 *
 * Run: npm test.
 */

const test = require('node:test');
const assert = require('node:assert/strict');
const { inspect } = require('node:util');
const m = require('./qwed-ucp-middleware');
const { version } = require('./package.json');

const SPEC_CHECKOUT = {
    ucp: { version: '2026-08-25' },
    id: 'chk_1',
    status: 'ready_for_complete',
    currency: 'USD',
    tax_rate: 0.0825,
    line_items: [{
        id: 'li_1', item: { id: 'var_1', title: 'Item', price: 5000 }, quantity: 2,
        totals: [{ type: 'subtotal', amount: 10000 }, { type: 'total', amount: 10000 }],
    }],
    totals: [
        { type: 'subtotal', amount: 10000 },
        { type: 'tax', amount: 825 },
        { type: 'total', amount: 10825 },
    ],
};

const DECIMAL_CHECKOUT = {
    id: 'chk_1',
    status: 'ready_for_complete',
    currency: 'USD',
    tax_rate: 0.0825,
    line_items: [{ id: 'li_1', quantity: 2, price: 50.00 }],
    totals: [
        { type: 'subtotal', amount: 100.00 },
        { type: 'tax', amount: 8.25 },
        { type: 'total', amount: 108.25 },
    ],
};

test('the default context: minor units of UCP 2026-08-25, rounded half up', () => {
    const result = m.verifyCheckoutLocally(SPEC_CHECKOUT);
    assert.equal(result.status, 'VERIFIED');
    assert.deepEqual(result.context, {
        amount_format: 'minor', spec_version: '2026-08-25', rounding_mode: 'half_up', qwed_ucp_version: version,
    });
    assert.equal(m.verifyCheckoutLocally(SPEC_CHECKOUT, { amountFormat: 'decimal' }).context.spec_version, null);
});

test('an unknown option value throws, in every entry point', () => {
    const bad = [
        { amountFormat: 'Minor' }, { amountFormat: 'minor ' }, { amountFormat: 'cents' }, { amountFormat: 'auto' },
        { amountFormat: '' }, { amountFormat: 1 },
        { specVersion: '2026-01-23' }, { specVersion: '2026-01-11' }, { specVersion: 'latest' },
        { specVersion: '2026-08-25\n' }, { specVersion: '\uff12\uff10\uff12\uff16-08-25' },
        { roundingMode: 'HALF_UP' }, { roundingMode: 'half-up' }, { roundingMode: 'floor' }, { roundingMode: true },
    ];
    const entryPoints = [
        o => m.createQWEDUCPMiddleware(o),
        o => m.verifyCheckoutLocally(SPEC_CHECKOUT, o),
        o => m.verifyTotalsMath(SPEC_CHECKOUT, o),
        o => m.verifyLineItems(SPEC_CHECKOUT, o),
        o => m.verifyState(SPEC_CHECKOUT, o),
    ];
    for (const options of bad) {
        for (const run of entryPoints) assert.throws(() => run(options), TypeError, JSON.stringify(options));
    }
    assert.throws(() => m.verifyTotalsMath(SPEC_CHECKOUT, 'decimal'), TypeError);
});

test('the format is never guessed', () => {
    // It declares no ucp.version, so the minor format has no version to read
    // it against; and 8.25 is no integer, so the Structure Guard refuses it,
    // as the Python verifier does.
    const untagged = m.verifyCheckoutLocally(DECIMAL_CHECKOUT);
    assert.deepEqual(untagged.details.map(d => d.status), ['UNVERIFIABLE', 'VERIFIED', 'FAILED', 'UNVERIFIABLE']);
    assert.equal(untagged.status, 'FAILED');
    assert.equal(untagged.verified, false);
    const tagged = { ...DECIMAL_CHECKOUT, ucp: { version: '2026-08-25' } };
    assert.equal(m.verifyCheckoutLocally(tagged).status, 'FAILED');
    assert.equal(m.verifyCheckoutLocally(DECIMAL_CHECKOUT, { amountFormat: 'decimal' }).status, 'VERIFIED');
    const asDecimal = m.verifyTotalsMath(SPEC_CHECKOUT, { amountFormat: 'decimal' });
    assert.equal(asDecimal.status, 'UNVERIFIABLE');
    assert.match(asDecimal.error, /follow no UCP version/);
});

test('a minor amount is an integer within +-(2^53 - 1), never NaN, infinity, a BigInt or text', () => {
    const values = [Number.NaN, Infinity, -Infinity, 2 ** 53, -(2 ** 53), 1e300, 100.5, '100', 100n, true, null, undefined,
        [100], { amount: 100 }, Number.MIN_VALUE];
    for (const value of values) {
        for (let slot = 0; slot < 3; slot++) {
            const totals = [{ type: 'subtotal', amount: 100 }, { type: 'tax', amount: 0 }, { type: 'total', amount: 100 }];
            totals[slot].amount = value;
            const result = m.verifyTotalsMath({ ucp: { version: '2026-08-25' }, currency: 'USD', totals });
            assert.equal(result.status, 'FAILED', `${inspect(value)} at ${slot}`);
        }
    }
    for (const value of [0, 100, 100.0, -0, Number.MAX_SAFE_INTEGER]) {
        const totals = [{ type: 'subtotal', amount: value }, { type: 'total', amount: value }];
        assert.equal(m.verifyTotalsMath({ ucp: { version: '2026-08-25' }, currency: 'USD', totals }).status,
            'VERIFIED', String(value));
    }
    // Balanced, so only the range check can refuse it.
    const over = [{ type: 'subtotal', amount: 2 ** 53 }, { type: 'total', amount: 2 ** 53 }];
    assert.equal(m.verifyTotalsMath({ ucp: { version: '2026-08-25' }, currency: 'USD', totals: over }).status, 'FAILED');
});

test('rounding modes, on a tie of 12.5', () => {
    const tie = tax => ({
        ucp: { version: '2026-08-25' }, currency: 'USD', tax_rate: '0.0125',
        totals: [{ type: 'subtotal', amount: 1000 }, { type: 'tax', amount: tax }, { type: 'total', amount: 1000 + tax }],
    });
    const expected = { half_up: 13, half_even: 12, down: 12, up: 13 };
    for (const [roundingMode, tax] of Object.entries(expected)) {
        assert.equal(m.verifyTotalsMath(tie(tax), { roundingMode }).status, 'VERIFIED', roundingMode);
        assert.equal(m.verifyTotalsMath(tie(25 - tax), { roundingMode }).status, 'FAILED', roundingMode);
    }
});

test('a payload declaring another version than the verifier reads is UNVERIFIABLE', () => {
    const older = { ...SPEC_CHECKOUT, ucp: { version: '2026-04-08' } };
    assert.equal(m.verifyTotalsMath(older).status, 'UNVERIFIABLE');
    assert.equal(m.verifyTotalsMath(older, { specVersion: '2026-04-08' }).status, 'VERIFIED');
    assert.equal(m.verifyTotalsMath(SPEC_CHECKOUT, { specVersion: '2026-04-08' }).status, 'UNVERIFIABLE');
});

test('a checkout that is not an object is refused by every guard', () => {
    for (const checkout of [null, undefined, [], 'x', 1]) {
        for (const guard of [m.verifyTotalsMath, m.verifyLineItems, m.verifyState]) {
            assert.equal(guard(checkout).status, 'FAILED');
        }
        for (const options of [undefined, { amountFormat: 'decimal' }]) {
            const result = m.verifyCheckoutLocally(checkout, options);
            assert.equal(result.status, 'FAILED', String(checkout));
            assert.equal(result.context.amount_format, options ? 'decimal' : 'minor');
        }
    }
});

/** The status the middleware answers a POST /checkout of `body` with (200 when it calls next). */
async function post(options, body) {
    const middleware = m.createQWEDUCPMiddleware(options);
    const req = {
        method: 'POST', originalUrl: '/checkout', url: '/checkout', baseUrl: '', path: '/checkout', body,
        is: type => type === 'application/json',
    };
    let status = null;
    const res = {
        set() { return res; },
        status(code) { status = code; return res; },
        json() { return res; },
    };
    await middleware(req, res, () => { status = 200; });
    return status;
}

test('the middleware reads minor units by default, decimals only when told', async () => {
    assert.equal(await post(undefined, SPEC_CHECKOUT), 200);
    assert.equal(await post(undefined, DECIMAL_CHECKOUT), 422);
    assert.equal(await post({ amountFormat: 'decimal' }, DECIMAL_CHECKOUT), 200);
    assert.equal(await post({ amountFormat: 'decimal' }, SPEC_CHECKOUT), 422);
});

test('the decimal format is deprecated: one warning per process, none for minor units', () => {
    const { spawnSync } = require('node:child_process');
    // Each run must exit cleanly: a crash must not pass for "no warning".
    const run = code => {
        const result = spawnSync(process.execPath, ['-e', code], { cwd: __dirname, encoding: 'utf8' });
        assert.equal(result.error, undefined);
        assert.equal(result.status, 0, result.stderr);
        return result.stderr;
    };
    const decimal = run(`
        const m = require('./qwed-ucp-middleware');
        m.verifyCheckoutLocally({}, { amountFormat: 'decimal' });
        m.verifyCheckoutLocally({}, { amountFormat: 'decimal' });
        m.createQWEDUCPMiddleware({ amountFormat: 'decimal' });`);
    assert.equal(decimal.split('QWED_UCP_DECIMAL_FORMAT').length - 1, 1, decimal);
    assert.match(decimal, /DeprecationWarning: amountFormat: 'decimal' is deprecated since qwed-ucp 0\.8\.0/);
    const minor = run(`
        const m = require('./qwed-ucp-middleware');
        m.verifyCheckoutLocally({}, {});
        m.verifyCheckoutLocally({}, { amountFormat: 'minor' });
        m.createQWEDUCPMiddleware({});`);
    assert.doesNotMatch(minor, /QWED_UCP_DECIMAL_FORMAT/, minor);
    // A second copy of the package (loaded afresh) shares the one warning.
    const twoCopies = run(`
        const path = require.resolve('./qwed-ucp-middleware');
        require(path).verifyCheckoutLocally({}, { amountFormat: 'decimal' });
        for (const key of Object.keys(require.cache)) delete require.cache[key];
        const again = require(path);
        again.verifyCheckoutLocally({}, { amountFormat: 'decimal' });`);
    assert.equal(twoCopies.split('QWED_UCP_DECIMAL_FORMAT').length - 1, 1, twoCopies);
    // A call that throws on another option warns not at all, so it uses up no
    // warning: a run of only such calls prints none. Anything but the expected
    // refusal is thrown again, so an unrelated crash cannot pass.
    const refusals = `
        const m = require('./qwed-ucp-middleware');
        const refused = (call, expected) => {
            try { call(); } catch (e) { if (!expected.test(e.message)) throw e; return; }
            throw new Error('not refused');
        };
        refused(() => m.verifyCheckoutLocally({}, { amountFormat: 'decimal', specVersion: 'invalid' }), /specVersion/);
        refused(() => m.verifyCheckoutLocally({}, { amountFormat: 'decimal', roundingMode: 'invalid' }), /roundingMode/);
        refused(() => m.createQWEDUCPMiddleware({ amountFormat: 'decimal', blockOnFailure: 'yes' }), /blockOnFailure/);
        refused(() => m.createQWEDUCPMiddleware({ amountFormat: 'decimal', blockOnFailure: false }), /acknowledgeFailOpen/);
        refused(() => m.createQWEDUCPMiddleware({ amountFormat: 'decimal', verifyPaths: '/checkout' }), /verifyPaths/);`;
    assert.doesNotMatch(run(refusals), /QWED_UCP_DECIMAL_FORMAT/);
    // After them, the first valid decimal call still warns, once.
    const thenValid = run(`${refusals}
        m.createQWEDUCPMiddleware({ amountFormat: 'decimal' });
        m.verifyCheckoutLocally({}, { amountFormat: 'decimal' });`);
    assert.equal(thenValid.split('QWED_UCP_DECIMAL_FORMAT').length - 1, 1, thenValid);
});
