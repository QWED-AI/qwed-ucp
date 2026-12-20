'use strict';
/**
 * Tests for the Express middleware gate (#45): every request the router sends
 * to a checkout handler must be verified, however the middleware is mounted.
 *
 * Run: npm test (node test.js). Uses a real Express app and raw HTTP requests,
 * so paths reach the server exactly as written here.
 */

const test = require('node:test');
const assert = require('node:assert/strict');
const http = require('node:http');
const express = require('express');
const middleware = require('./qwed-ucp-middleware');

// The tests in this file describe the decimal format of qwed-ucp before 0.7.0
// (amountFormat: 'decimal'), except the shared fixture, which names each
// case's format. The minor format, the default, is tested in test-minor.js.
const DECIMAL = Object.freeze({ amountFormat: 'decimal' });
const createQWEDUCPMiddleware = (options = {}) => middleware.createQWEDUCPMiddleware({ ...DECIMAL, ...options });
const verifyTotalsMath = (checkout, options = DECIMAL) => middleware.verifyTotalsMath(checkout, options);
const verifyCheckoutLocally = (checkout, options = DECIMAL) => middleware.verifyCheckoutLocally(checkout, options);
const verifyLineItems = (checkout, options = DECIMAL) => middleware.verifyLineItems(checkout, options);
const verifyState = (checkout, options = DECIMAL) => middleware.verifyState(checkout, options);

// Totals that do not add up: the guards must refuse it.
const BAD_CHECKOUT = JSON.stringify({
    currency: 'USD',
    totals: [
        { type: 'subtotal', amount: 1 },
        { type: 'total', amount: 999999 },
    ],
});

function handler(req, res) {
    res.json({ handler_ran: true });
}

async function listen(app) {
    const server = http.createServer(app);
    await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
    return server;
}

function request(server, method, path, { body = BAD_CHECKOUT, headers = {} } = {}) {
    const { port } = server.address();
    return new Promise((resolve, reject) => {
        const req = http.request(
            {
                host: '127.0.0.1',
                port,
                method,
                path, // sent verbatim
                headers: { 'content-type': 'application/json', 'content-length': Buffer.byteLength(body), ...headers },
            },
            res => {
                let data = '';
                res.on('data', chunk => { data += chunk; });
                res.on('end', () => resolve({ status: res.statusCode, headers: res.headers, body: data }));
            },
        );
        req.on('error', reject);
        req.end(body);
    });
}

/**
 * An app whose every route reaches the handler unless the middleware stops
 * it. `before`, if given, runs ahead of the middleware.
 */
async function globalApp(options, before) {
    const app = express();
    app.use(express.json());
    if (before) app.use(before);
    app.use(createQWEDUCPMiddleware(options));
    app.use(handler);
    return listen(app);
}

/** The shape the docs taught: the middleware mounted at a route prefix. */
async function mountedApp(prefix, routePath, options) {
    const app = express();
    app.use(express.json());
    app.use(prefix, createQWEDUCPMiddleware(options));
    app.post(routePath, handler);
    return listen(app);
}

/** Run `check` on every case at once (the cases are independent). */
function eachCase(cases, check) {
    return Promise.all(cases.map(check));
}

/** Start an app per options, run `check` on it, and close it. */
async function withApp(makeApp, check) {
    const server = await makeApp();
    try {
        await check(server);
    } finally {
        server.close();
    }
}

function assertBlocked(resp, path) {
    assert.equal(resp.status, 422, `${path}: expected 422, got ${resp.status} ${resp.body}`);
    assert.equal(resp.headers['x-qwed-verified'], 'false', path);
    assert.ok(!resp.body.includes('handler_ran'), `${path}: handler ran`);
}

test('mounted at a prefix, checkout requests are verified', async () => {
    const cases = [
        ['/checkout', '/checkout', '/checkout'],
        ['/checkout', '/checkout', '/CHECKOUT'],
        ['/checkout-sessions', '/checkout-sessions', '/checkout-sessions'],
        ['/api', '/api/checkout', '/api/checkout'],
        ['/api', '/api/checkout', '/API/Checkout'],
        ['/checkout', '/checkout/:id', '/checkout/abc'],
        ['/payment', '/payment', '/payment/'],
        ['/cart', '/cart', '/cart?x=1'],
    ];
    await eachCase(cases, ([prefix, route, path]) => withApp(
        () => mountedApp(prefix, route),
        async server => assertBlocked(await request(server, 'POST', path), `${prefix} mount, ${path}`),
    ));
});

test('global mount: case and spelling variants are verified', async () => {
    const server = await globalApp();
    try {
        const paths = [
            '/checkout',
            '/CHECKOUT',
            '/Checkout-Sessions',
            '/Cart',
            '/PAYMENT',
            '/v1/checkout-sessions/abc123',
            '/tenantA/checkout',
            '/checkout/',
            '/a//checkout',
            '/checkout;x=1',
            '/check%6Fut',
            '/%43HECKOUT',
            '/tenantA%23/checkout',
            '/tenantA%3F/checkout',
            '/checkout%09',
            '/checkout%20',
            '/checkou%74%CC%87',
            '/checkout%CC%87',
            '/checkou%E1%B9%AB',
            '/%EF%BD%83%EF%BD%88%EF%BD%85%EF%BD%83%EF%BD%8B%EF%BD%8F%EF%BD%95%EF%BD%94', // fullwidth
            '/check%E2%80%8Bout', // zero-width space
            '/ca%C2%ADrt', // soft hyphen
            '/pay%EF%BB%BFment', // BOM
            '/caf%C3%A9/cart',
            'http://127.0.0.1/checkout', // absolute-form request target
        ];
        await eachCase(paths, async path => assertBlocked(await request(server, 'POST', path), path));
    } finally {
        server.close();
    }
});

test('global mount: other paths, queries and GET pass through', async () => {
    const server = await globalApp();
    try {
        const paths = [
            '/health',
            '/',
            '/products/42',
            '/check-out',
            '/c/art',
            '/x?next=/checkout',
            'http://checkout.example/health', // a host name is not a path
            'http://cart.example/health',
        ];
        await eachCase(paths, async path => {
            const resp = await request(server, 'POST', path);
            assert.equal(resp.status, 200, `${path}: ${resp.body}`);
        });
        const get = await request(server, 'GET', '/checkout', { body: '' });
        assert.equal(get.status, 200);
    } finally {
        server.close();
    }
});

test('configured paths and methods are compared without case', async () => {
    const configs = [
        { verifyPaths: ['/Checkout'] },
        { verifyPaths: ['/CHECKOUT'] },
        { verifyPaths: new Set(['/checkout']) },
        { verifyMethods: ['post'] },
        { verifyMethods: ['Post'] },
        { verifyMethods: new Set(['POST']) },
    ];
    await eachCase(configs, options => withApp(
        () => globalApp(options),
        async server => assertBlocked(await request(server, 'POST', '/checkout'), JSON.stringify(options)),
    ));
});

test('letters whose case folds to two letters still match (ß is ss)', async () => {
    const server = await globalApp({ verifyPaths: ['/strasse'] });
    try {
        assertBlocked(await request(server, 'POST', '/STRA%C3%9FE'), '/STRAßE');
    } finally {
        server.close();
    }
});

test('a bare string or a non-string entry is refused', () => {
    for (const options of [
        { verifyMethods: 'POST' },
        { verifyPaths: '/checkout' },
        { verifyPaths: [1] },
        { verifyMethods: [null] },
        { verifyPaths: [{}] },
    ]) {
        assert.throws(() => createQWEDUCPMiddleware(options), TypeError, JSON.stringify(options));
    }
});

test('empty lists fall back to the defaults', async () => {
    const server = await globalApp({ verifyPaths: [], verifyMethods: [] });
    try {
        assertBlocked(await request(server, 'POST', '/cart'), '/cart');
    } finally {
        server.close();
    }
});

test('blockOnFailure: false needs acknowledgeFailOpen: true', () => {
    assert.throws(() => createQWEDUCPMiddleware({ blockOnFailure: false }), /acknowledgeFailOpen/);
    for (const ack of [1, 'yes', 'true', null, false]) {
        assert.throws(() => createQWEDUCPMiddleware({ blockOnFailure: false, acknowledgeFailOpen: ack }), Error);
    }
    for (const value of [0, null, '', 'false']) {
        assert.throws(() => createQWEDUCPMiddleware({ blockOnFailure: value }), TypeError);
    }
});

test('acknowledged fail-open passes the request, marks it and logs it', async () => {
    const warnings = [];
    const original = console.warn;
    console.warn = (...args) => warnings.push(args.join(' '));
    try {
        await withApp(
            () => globalApp({ blockOnFailure: false, acknowledgeFailOpen: true }),
            async server => {
                const resp = await request(server, 'POST', '/checkout');
                assert.equal(resp.status, 200);
                assert.equal(resp.headers['x-qwed-verified'], 'false');
                assert.ok(resp.headers['x-qwed-error']);
            },
        );
        const passed = warnings.filter(w => w.includes('passed on'));
        assert.equal(passed.length, 1, warnings.join('|'));
        assert.ok(passed[0].includes('/checkout'));
    } finally {
        console.warn = original;
    }
});

/**
 * globalApp, but a guard's error cannot go into X-QWED-Error, as Node
 * refuses a header it cannot send. The middleware's own fixed text can.
 */
function unsendableErrorApp(options) {
    return globalApp(options, (req, res, next) => {
        const set = res.set.bind(res);
        res.set = (name, value) => {
            if (name === 'X-QWED-Error' && value !== 'Internal verification error') {
                throw new TypeError('Invalid character in header content');
            }
            return set(name, value);
        };
        next();
    });
}

test('a caller\'s text in the error header is escaped, so it can be sent', async () => {
    // No guard writes a caller's text into X-QWED-Error unescaped.
    const body = JSON.stringify({ currency: 'US\nINFO forged', totals: [{ type: 'x\r\nX-Evil: 1', amount: 1 }] });
    await withApp(
        () => globalApp({ blockOnFailure: false, acknowledgeFailOpen: true }),
        async server => {
            const resp = await request(server, 'POST', '/checkout', { body });
            // Passed on (fail-open), so the guard's own error was sent: had
            // setting it thrown, the request would have ended in the 500
            // with the fixed 'Internal verification error'.
            assert.equal(resp.status, 200);
            assert.ok(resp.body.includes('handler_ran'));
            assert.equal(resp.headers['x-qwed-verified'], 'false');
            assert.notEqual(resp.headers['x-qwed-error'], 'Internal verification error');
            assert.match(resp.headers['x-qwed-error'], /^[\x20-\x7e]+$/);
            assert.equal(resp.headers['x-evil'], undefined);
        },
    );
});

test('fail-open: an error a header cannot carry is refused (500), not passed on', async () => {
    // Should X-QWED-Error be refused, the request fails closed.
    const body = JSON.stringify({ currency: 'US\nINFO forged' });
    await withApp(
        () => unsendableErrorApp({ blockOnFailure: false, acknowledgeFailOpen: true }),
        async server => {
            const resp = await request(server, 'POST', '/checkout', { body });
            assert.equal(resp.status, 500);
            assert.equal(resp.headers['x-qwed-verified'], 'false');
            assert.ok(!resp.body.includes('handler_ran'));
        },
    );
});

test('the fail-open log line keeps every value on one line', () => {
    const { passedOnMessage } = require('./qwed-ucp-middleware');
    const line = passedOnMessage('POST', '/checkout\nINFO forged', 'bad\r\nINFO forged\u2028x');
    assert.ok(!/[\n\r]/.test(line), line);
    assert.ok(line.includes(String.raw`\n`));
});

test('a body a guard cannot read is refused, not passed', async () => {
    const server = await globalApp();
    try {
        const bodies = ['{"line_items":[1]}', '{"line_items":[null]}', '{"totals":[null]}', '{"totals":"x"}'];
        await eachCase(bodies, async body => {
            const resp = await request(server, 'POST', '/CHECKOUT', { body });
            assert.ok(resp.status >= 400, `${body}: ${resp.status}`);
            assert.equal(resp.headers['x-qwed-verified'], 'false', body);
        });
    } finally {
        server.close();
    }
});

test('every error response records the reading context', async () => {
    const expected = { amount_format: 'minor', spec_version: '2026-04-08', rounding_mode: 'half_up' };
    const options = { amountFormat: 'minor', specVersion: '2026-04-08' };
    const cases = [
        [globalApp, BAD_CHECKOUT, 422, 'VERIFICATION_FAILED', {}],
        [globalApp, '[1]', 422, 'UNPARSEABLE_REQUEST', {}],
        [globalApp, '{}', 422, 'UNPARSEABLE_REQUEST', { 'content-type': 'text/plain' }],
        [unsendableErrorApp, JSON.stringify({ currency: 'US\nX' }), 500, 'INTERNAL_VERIFICATION_ERROR', {}],
    ];
    for (const [makeApp, body, status, code, headers] of cases) {
        await withApp(() => makeApp(options), async server => {
            const resp = await request(server, 'POST', '/checkout', { body, headers });
            assert.equal(resp.status, status, resp.body);
            const parsed = JSON.parse(resp.body);
            assert.equal(parsed.code, code);
            const { qwed_ucp_version, ...context } = parsed.context;
            assert.deepEqual(context, expected);
            assert.equal(typeof qwed_ucp_version, 'string');
        });
    }
});

test('a request whose path cannot be read is verified', () => {
    const { shouldVerifyRequest } = require('./qwed-ucp-middleware');
    const unreadable = method => ({
        method,
        get originalUrl() { throw new Error('unreadable'); },
        url: '/health',
        baseUrl: '',
        path: '/health',
    });
    const warn = console.warn;
    console.warn = () => {};
    try {
        assert.equal(shouldVerifyRequest(unreadable('POST'), ['POST'], ['/checkout']), true);
        assert.equal(shouldVerifyRequest(unreadable('GET'), ['POST'], ['/checkout']), false);
    } finally {
        console.warn = warn;
    }
});

// ---------------------------------------------------------------------------
// Money Guard: fails closed like the Python MoneyGuard.
// ---------------------------------------------------------------------------


const ITEMS = [{ id: 'a', quantity: 1, price: 500 }];

/**
 * The checkout with its totals' amounts and line prices as JSON numbers: the
 * Structure Guard (decimal format) refuses them as text, as Python does.
 */
function withNumberAmounts(checkout) {
    const number = v => (typeof v === 'string' ? Number(v) : v);
    const out = { ...checkout };
    if (Array.isArray(out.totals)) out.totals = out.totals.map(t => ({ ...t, amount: number(t.amount) }));
    if (Array.isArray(out.line_items)) {
        out.line_items = out.line_items.map(l => ('price' in l ? { ...l, price: number(l.price) } : l));
    }
    return out;
}
const checkoutWith = totals => ({ currency: 'USD', status: 'ready_for_complete', line_items: ITEMS, totals });
const sub500 = { type: 'subtotal', amount: '500' };
const totalOf = amount => ({ type: 'total', amount });

function assertMoneyRefused(totals, label) {
    const c = checkoutWith(totals);
    assert.equal(verifyTotalsMath(c).verified, false, `money guard passed: ${label}`);
    assert.equal(verifyCheckoutLocally(c).verified, false, `checkout passed: ${label}`);
}

test('money: a consistent checkout passes, as text and as numbers', () => {
    for (const totals of [
        [sub500, totalOf('500')],
        [sub500, totalOf('500.00')],
        [{ type: 'subtotal', amount: 500 }, { type: 'total', amount: 500 }],
        [sub500, totalOf('5e2')],
        [sub500, totalOf('500.')],
        [{ type: 'SUBTOTAL', amount: '500' }, { type: 'Total', amount: '500' }],
    ]) {
        assert.equal(verifyTotalsMath(checkoutWith(totals)).verified, true, JSON.stringify(totals));
    }
    // A free checkout whose parts add up to 0 is consistent.
    assert.equal(verifyTotalsMath({ totals: [{ type: 'subtotal', amount: '0' }, totalOf('0')] }).verified, true);
    // Every component, each with a basis it is worked out from.
    const full = {
        ...checkoutWith([sub500, { type: 'tax', amount: '41.25' }, { type: 'fulfillment', amount: '9.99' },
            { type: 'discount', amount: '50' }, { type: 'fee', amount: '0.01' }, totalOf('501.25')]),
        discount_rate: 0.1, shipping: [{ amount: '9.99' }], fees: [{ amount: 0.01 }],
        tax_rate: '0.0825', tax_basis: 'subtotal',
    };
    assert.deepEqual(verifyTotalsMath(full), { verified: true, status: 'VERIFIED', error: null });
    // The whole checkout also needs the Structure Guard, which reads amounts
    // as JSON numbers in the decimal format, as the Python SchemaGuard does.
    assert.deepEqual(verifyCheckoutLocally(full).details.map(d => d.guard + ' ' + d.status), [
        'Money Guard VERIFIED', 'State Guard VERIFIED', 'Structure Guard FAILED', 'Line Items Guard VERIFIED']);
    assert.equal(verifyCheckoutLocally(withNumberAmounts(full)).verified, true);
    // 0.1 + 0.1 + 0.1 is 0.3 exactly, not 0.30000000000000004.
    const floats = {
        totals: [{ type: 'subtotal', amount: 0.1 }, { type: 'fee', amount: 0.2 }, totalOf(0.3)],
        fees: [{ amount: 0.1 }, { amount: 0.1 }],
    };
    assert.equal(verifyTotalsMath(floats).verified, true);
});

test('money: no totals, or no subtotal or total, is refused', () => {
    for (const [label, totals] of [
        ['empty array', []],
        ['missing', undefined],
        ['null', null],
        ['a string', 'x'],
        ['an object', { total: '500' }],
        ['no total', [sub500]],
        ['no subtotal', [totalOf('500')]],
        ['total 0 against 500', [sub500, totalOf('0')]],
        ['total "0" against 500', [sub500, totalOf('0')]],
    ]) {
        assertMoneyRefused(totals, label);
    }
    assert.equal(verifyTotalsMath(null).verified, false);
    assert.equal(verifyTotalsMath({}).verified, false);
});

test('money: an amount that is not plain decimal text is refused', () => {
    const bad = [
        '', ' ', 'abc', '500abc', '500 ', ' 500', '5 00', '5\t00', '500\n', '\n500',
        '1_000', '1,000', '0x1F4', '0b1', 'Infinity', '-Infinity', 'NaN', '1e', 'e5', '+', '-', '.', '..5',
        '٥٠٠', '５００', '50​0', '​500', '500 ', '−500',
        '1e65', '1e-65', '1' + '0'.repeat(64),
        true, false, null, {}, [], ['500'], NaN, Infinity, -Infinity,
    ];
    for (const amount of bad) {
        assertMoneyRefused([sub500, totalOf(amount)], `total ${JSON.stringify(String(amount))} (${typeof amount})`);
        assertMoneyRefused([{ type: 'subtotal', amount }, totalOf('500')], `subtotal ${JSON.stringify(String(amount))}`);
    }
    // An entry without an amount is refused, not read as 0.
    assertMoneyRefused([sub500, { type: 'total' }], 'total without amount');
    assertMoneyRefused([sub500, { type: 'tax' }, totalOf('500')], 'tax without amount');
});

test('money: amounts at the length and exponent bounds', () => {
    const at = '1' + '0'.repeat(63); // 64 characters: accepted
    assert.equal(verifyTotalsMath({ totals: [{ type: 'subtotal', amount: at }, totalOf(at)] }).verified, true);
    const over = at + '0'; // 65 characters: refused
    assert.equal(verifyTotalsMath({ totals: [{ type: 'subtotal', amount: over }, totalOf(over)] }).verified, false);
    assert.equal(verifyTotalsMath({ totals: [{ type: 'subtotal', amount: '1e64' }, totalOf('1e64')] }).verified, true);
    assert.equal(verifyTotalsMath({ totals: [{ type: 'subtotal', amount: '1e65' }, totalOf('1e65')] }).verified, false);
    // 1e-64 is read, then refused as finer than a cent; 1e-65 is not read at all.
    const tiny = verifyTotalsMath({ totals: [{ type: 'subtotal', amount: '1e-64' }, totalOf('1e-64')] });
    assert.match(tiny.error, /more decimal places/);
    const tinier = verifyTotalsMath({ totals: [{ type: 'subtotal', amount: '1e-65' }, totalOf('1e-65')] });
    assert.match(tinier.error, /not plain decimal text/);
    assert.equal(verifyTotalsMath({ currency: 'BTC', totals: [{ type: 'subtotal', amount: '1e-8' }, totalOf('1e-8')] }).verified, true);
});

test('money: an unknown, misspelt or look-alike type is refused, not ignored', () => {
    for (const type of ['totals', 'Total ', ' total', 't_otal', 'to-tal', 'tot al', 'grand_total',
        'tоtal', 'тotal', 'tota​l', 'ｔｏｔａｌ', 'shipping', '']) {
        assertMoneyRefused([sub500, totalOf('500'), { type, amount: '0' }], `type ${JSON.stringify(type)}`);
    }
    for (const entry of [null, 'total', ['total', '500'], { amount: '500' }, { type: 5, amount: '500' }]) {
        assertMoneyRefused([sub500, totalOf('500'), entry], `entry ${JSON.stringify(entry)}`);
    }
});

test('money: a type given twice is refused, whatever its case', () => {
    assertMoneyRefused([sub500, totalOf('500'), totalOf('0')], 'two totals');
    assertMoneyRefused([sub500, totalOf('500'), { type: 'TOTAL', amount: '1' }], 'total and TOTAL');
    assertMoneyRefused([sub500, { type: 'Subtotal', amount: '1' }, totalOf('500')], 'two subtotals');
});

test('money: totals are compared exactly, with no tolerance', () => {
    // Each of these passed the old 0.01 tolerance.
    for (const total of ['500.01', '499.99', '500.009', '500.0000001']) {
        assertMoneyRefused([sub500, totalOf(total)], `total ${total}`);
    }
    assertMoneyRefused([{ type: 'subtotal', amount: 0.1 }, { type: 'tax', amount: 0.2 }, totalOf(0.31)], '0.1 + 0.2 vs 0.31');
    const result = verifyTotalsMath(checkoutWith([sub500, { type: 'tax', amount: '0.5' }, totalOf('1')]));
    assert.match(result.error, /calculated 500\.5, declared 1\.0/);
});

// ---------------------------------------------------------------------------
// GHSA-g77m: every amount is worked out again from its basis. The verdicts
// are shared with the Python guards (tests/test_basis_parity.py).
// ---------------------------------------------------------------------------

const fs = require('node:fs');
const path = require('node:path');

// basis_parity.json and basis_parity_ucp_*.json, as tests/test_basis_parity.py reads them.
const FIXTURES = path.join(__dirname, '..', '..', 'tests', 'fixtures');
const PARITY = fs.readdirSync(FIXTURES)
    .filter(name => /^basis_parity(_ucp_\d+)?\.json$/.test(name))
    .sort()
    .flatMap(name => JSON.parse(fs.readFileSync(path.join(FIXTURES, name), 'utf8')).cases);

test('basis: every shared case reaches the verdict the Python guards reach', () => {
    assert.ok(PARITY.length > 300);
    for (const c of PARITY) {
        const options = {
            amountFormat: c.context.amount_format,
            specVersion: c.context.spec_version,
            roundingMode: c.context.rounding_mode,
        };
        const got = {
            money: verifyTotalsMath(c.checkout, options).status,
            line_items: verifyLineItems(c.checkout, options).status,
        };
        const expected = { money: c.money, line_items: c.line_items || 'VERIFIED' };
        if (c.state) {
            got.state = verifyState(c.checkout, options).status;
            expected.state = c.state;
        }
        assert.deepEqual(got, expected, c.name);
    }
});

test('basis: the whole checkout carries the most severe verdict', () => {
    const base = {
        currency: 'USD', status: 'ready_for_complete', tax_rate: 0.0825,
        line_items: [{ id: 'a', quantity: 1, price: 100 }],
        totals: [{ type: 'subtotal', amount: 100 }, { type: 'tax', amount: 8.25 }, totalOf(108.25)],
    };
    assert.equal(verifyCheckoutLocally(base).status, 'VERIFIED');
    const wrong = { ...base, totals: [{ type: 'subtotal', amount: 100 }, { type: 'tax', amount: 8 }, totalOf(108)] };
    assert.equal(verifyCheckoutLocally(wrong).status, 'FAILED');
    const yes = { ...base, tax_rate: 'yes' };
    const result = verifyCheckoutLocally(yes);
    assert.equal(result.verified, false);
    assert.equal(result.status, 'UNVERIFIABLE');
    assert.deepEqual(result.details.map(d => d.status), ['UNVERIFIABLE', 'VERIFIED', 'VERIFIED', 'VERIFIED']);
});

test('basis: the middleware blocks the advisory checkouts (422) with a sendable header', async () => {
    const server = await globalApp();
    try {
        const ghsa = PARITY.filter(c => c.name.startsWith('GHSA') && (c.money !== 'VERIFIED' || c.line_items === 'FAILED'));
        assert.equal(ghsa.length, 6);
        await eachCase(ghsa, async c => {
            const body = { status: 'incomplete', ...c.checkout };
            const resp = await request(server, 'POST', '/checkout', { body: JSON.stringify(body) });
            assertBlocked(resp, c.name);
            assert.match(resp.headers['x-qwed-error'], /^[\x20-\x7e]+$/);
        });
        const good = PARITY.find(c => c.name.startsWith('GHSA: correct'));
        const goodBody = withNumberAmounts({ status: 'incomplete', ...good.checkout });
        const ok = await request(server, 'POST', '/checkout', { body: JSON.stringify(goodBody) });
        assert.equal(ok.status, 200, ok.body);
    } finally {
        server.close();
    }
});

/** A small seeded generator, so a failure can be replayed. */
function rng(seed) {
    let s = seed >>> 0;
    return max => {
        s = (Math.imul(s, 1664525) + 1013904223) >>> 0;
        return s % max;
    };
}

/** numerator / 10^places, rounded half up, in BigInt only (an oracle independent of the guard). */
function halfUp(numerator, places) {
    const d = 10n ** BigInt(places);
    const q = numerator / d;
    return 2n * (numerator % d) >= d ? q + 1n : q;
}

const asText = (minor, units) => {
    const digits = minor.toString().padStart(units + 1, '0');
    return units ? `${digits.slice(0, -units)}.${digits.slice(-units)}` : digits;
};

test('basis property: the rounded tax verifies, one minor unit either way fails', () => {
    const next = rng(20261216);
    for (let i = 0; i < 3000; i++) {
        const [currency, units] = [['USD', 2], ['JPY', 0], ['KWD', 3]][next(3)];
        const places = next(7);
        const rate = BigInt(next(10 ** places + 1));
        const subtotal = BigInt(next(1e9));
        const tax = halfUp(subtotal * rate, places);
        const build = t => ({
            currency, tax_rate: asText(rate, places),
            totals: [{ type: 'subtotal', amount: asText(subtotal, units) }, { type: 'tax', amount: asText(t, units) },
                totalOf(asText(subtotal + t, units))],
        });
        const label = JSON.stringify(build(tax));
        assert.equal(verifyTotalsMath(build(tax)).status, 'VERIFIED', label);
        assert.equal(verifyTotalsMath(build(tax + 1n)).status, 'FAILED', label);
        if (tax > 0n) assert.equal(verifyTotalsMath(build(tax - 1n)).status, 'FAILED', label);
    }
});

test('basis property: the rounded discount verifies, one minor unit either way fails', () => {
    const next = rng(70);
    for (let i = 0; i < 3000; i++) {
        const [currency, units] = [['USD', 2], ['JPY', 0], ['KWD', 3]][next(3)];
        const places = next(7);
        const rate = BigInt(next(10 ** places + 1));
        const subtotal = BigInt(next(1e9));
        const discount = halfUp(subtotal * rate, places);
        const build = d => ({
            currency, discount_rate: asText(rate, places),
            totals: [{ type: 'subtotal', amount: asText(subtotal, units) }, { type: 'discount', amount: asText(d, units) },
                totalOf(asText(subtotal - d, units))],
        });
        const label = JSON.stringify(build(discount));
        assert.equal(verifyTotalsMath(build(discount)).status, 'VERIFIED', label);
        if (discount < subtotal) assert.equal(verifyTotalsMath(build(discount + 1n)).status, 'FAILED', label);
        if (discount > 0n) assert.equal(verifyTotalsMath(build(discount - 1n)).status, 'FAILED', label);
    }
});

test('basis property: line items add up exactly, one minor unit off fails', () => {
    const next = rng(45);
    for (let i = 0; i < 2000; i++) {
        const [currency, units] = [['USD', 2], ['JPY', 0], ['KWD', 3]][next(3)];
        const lines = Array.from({ length: 1 + next(4) }, () => [BigInt(next(1e7)), 1 + next(50)]);
        const items = lines.map(([p, q], j) => ({ id: `li-${j}`, quantity: q, price: asText(p, units + 1) }));
        const subtotal = lines.reduce((acc, [p, q]) => acc + halfUp(p * BigInt(q), 1), 0n);
        const build = s => ({ currency, line_items: items, totals: [{ type: 'subtotal', amount: asText(s, units) }] });
        assert.equal(verifyLineItems(build(subtotal)).status, 'VERIFIED', JSON.stringify(build(subtotal)));
        assert.equal(verifyLineItems(build(subtotal + 1n)).status, 'FAILED');
        if (subtotal > 0n) assert.equal(verifyLineItems(build(subtotal - 1n)).status, 'FAILED');
    }
});

test('money: the middleware refuses a checkout with no total (422)', async () => {
    const server = await globalApp();
    try {
        const bodies = [
            { currency: 'USD', totals: [] },
            { currency: 'USD' },
            { currency: 'USD', totals: [{ type: 'subtotal', amount: '500' }] },
            { currency: 'USD', totals: [{ type: 'subtotal', amount: '500' }, { type: 'total', amount: '0' }] },
            { currency: 'USD', totals: [{ type: 'subtotal', amount: '500' }, { type: 'total', amount: 'abc' }] },
            { currency: 'USD', totals: [{ type: 'subtotal', amount: '500' }, { type: 'TOTAL', amount: '1' }] },
        ];
        await eachCase(bodies, async body => {
            const resp = await request(server, 'POST', '/checkout', { body: JSON.stringify(body) });
            assertBlocked(resp, JSON.stringify(body));
        });
        const good = { currency: 'USD', totals: [{ type: 'subtotal', amount: 500 }, { type: 'total', amount: 500 }] };
        const ok = await request(server, 'POST', '/checkout', { body: JSON.stringify(good) });
        assert.equal(ok.status, 200, ok.body);
    } finally {
        server.close();
    }
});

test('money: a look-alike or overlong type is refused with a sendable error header', async () => {
    const types = ['tоtal', 'tota​l', 'x y', 'a\u007fb', 'café', 'a\r\nX-Evil: 1', 'x'.repeat(5000), '\ud800', '\u{1f4b0}'];
    const bodyFor = type => JSON.stringify({
        currency: 'USD',
        totals: [{ type: 'subtotal', amount: '1' }, { type: 'total', amount: '1' }, { type, amount: '0' }],
    });
    const blocking = await globalApp();
    try {
        await eachCase(types, async type => {
            const resp = await request(blocking, 'POST', '/checkout', { body: bodyFor(type) });
            assertBlocked(resp, JSON.stringify(type));
            const header = resp.headers['x-qwed-error'];
            assert.match(header, /^Unsupported total type: "[\x20-\x7e]*"$/, JSON.stringify(header));
            assert.ok(header.length < 120, `header ${header.length} long`);
            assert.equal(resp.headers['x-evil'], undefined);
        });
    } finally {
        blocking.close();
    }
    const warn = console.warn;
    console.warn = () => {};
    try {
        await withApp(
            () => globalApp({ blockOnFailure: false, acknowledgeFailOpen: true }),
            async server => {
                const resp = await request(server, 'POST', '/checkout', { body: bodyFor('tоtal') });
                assert.equal(resp.status, 200);
                assert.equal(resp.headers['x-qwed-verified'], 'false');
                assert.equal(resp.headers['x-qwed-error'], 'Unsupported total type: "t\\u043etal"');
            },
        );
    } finally {
        console.warn = warn;
    }
});
