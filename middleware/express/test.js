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
const { createQWEDUCPMiddleware } = require('./qwed-ucp-middleware');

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

/** An app whose every route reaches the handler unless the middleware stops it. */
async function globalApp(options) {
    const app = express();
    app.use(express.json());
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

function assertBlocked(resp, path) {
    assert.equal(resp.status, 422, `${path}: expected 422, got ${resp.status} ${resp.body}`);
    assert.equal(resp.headers['x-qwed-verified'], 'false', path);
    assert.ok(!resp.body.includes('handler_ran'), `${path}: handler ran`);
}

test('mounted at a prefix, checkout requests are verified', async t => {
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
    for (const [prefix, route, path] of cases) {
        const server = await mountedApp(prefix, route);
        try {
            assertBlocked(await request(server, 'POST', path), `${prefix} mount, ${path}`);
        } finally {
            server.close();
        }
    }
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
        for (const path of paths) {
            assertBlocked(await request(server, 'POST', path), path);
        }
    } finally {
        server.close();
    }
});

test('global mount: other paths, queries and GET pass through', async () => {
    const server = await globalApp();
    try {
        for (const path of ['/health', '/', '/products/42', '/check-out', '/c/art', '/x?next=/checkout']) {
            const resp = await request(server, 'POST', path);
            assert.equal(resp.status, 200, `${path}: ${resp.body}`);
        }
        const get = await request(server, 'GET', '/checkout', { body: '' });
        assert.equal(get.status, 200);
    } finally {
        server.close();
    }
});

test('configured paths and methods are compared without case', async () => {
    for (const options of [
        { verifyPaths: ['/Checkout'] },
        { verifyPaths: ['/CHECKOUT'] },
        { verifyMethods: ['post'] },
        { verifyMethods: ['Post'] },
    ]) {
        const server = await globalApp(options);
        try {
            assertBlocked(await request(server, 'POST', '/checkout'), JSON.stringify(options));
        } finally {
            server.close();
        }
    }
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
    const server = await globalApp({ blockOnFailure: false, acknowledgeFailOpen: true });
    try {
        const resp = await request(server, 'POST', '/checkout%0AINFO%20forged');
        assert.equal(resp.status, 200);
        assert.equal(resp.headers['x-qwed-verified'], 'false');
        const passed = warnings.filter(w => w.includes('passed on'));
        assert.ok(passed.length > 0, warnings.join('\n'));
        assert.ok(passed.every(w => !w.includes('\n')), 'a logged path forged a log line');
    } finally {
        console.warn = original;
        server.close();
    }
});

test('a newline in a logged error cannot forge a log line', async () => {
    // The currency guard puts the request's currency into its error; a newline
    // there must stay escaped in the fail-open log.
    const warnings = [];
    const original = console.warn;
    console.warn = (...args) => warnings.push(args.join(' '));
    try {
        const mw = createQWEDUCPMiddleware({ blockOnFailure: false, acknowledgeFailOpen: true });
        const req = {
            method: 'POST', originalUrl: '/checkout', url: '/checkout', baseUrl: '', path: '/checkout',
            body: { currency: 'US\nINFO forged' }, is: () => true,
        };
        const res = { set() { return this; }, status() { return this; }, json() { return this; } };
        let nextCalled = false;
        await mw(req, res, () => { nextCalled = true; });
        assert.ok(nextCalled);
        const passed = warnings.filter(w => w.includes('passed on'));
        assert.ok(passed.length > 0, warnings.join('|'));
        assert.ok(passed.every(w => !w.includes('\n')), 'a logged error forged a log line');
    } finally {
        console.warn = original;
    }
});

test('a body a guard cannot read is refused, not passed', async () => {
    const server = await globalApp();
    try {
        for (const body of ['{"line_items":[1]}', '{"line_items":[null]}', '{"totals":[null]}', '{"totals":"x"}']) {
            const resp = await request(server, 'POST', '/CHECKOUT', { body });
            assert.ok(resp.status >= 400, `${body}: ${resp.status}`);
            assert.equal(resp.headers['x-qwed-verified'], 'false', body);
        }
    } finally {
        server.close();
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
