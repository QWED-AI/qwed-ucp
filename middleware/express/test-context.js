'use strict';
/**
 * The canonical encoding and the Verification Context document (#80),
 * against qwed-verification's shared vectors and the cases shared with the
 * Python verifier (tests/fixtures/verification_context_parity.json).
 *
 * Run: npm test.
 */

const test = require('node:test');
const assert = require('node:assert/strict');
const crypto = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');
const { canonicalJson, sha256Ref, CanonicalJsonError } = require('./canonical');
const m = require('./qwed-ucp-middleware');
const index = require('./index');
const { version } = require('./package.json');

const FIXTURES = path.join(__dirname, '..', '..', 'tests', 'fixtures');
const load = name => JSON.parse(fs.readFileSync(path.join(FIXTURES, name), 'utf8'));
const ENCODING = load('qwed_verification/canonical-json.json');
const DOCUMENTS = load('qwed_verification/verification-context.json');
const PARITY = load('verification_context_parity.json');

/**
 * JSON text read as the canonical encoding reads it (RFC 8785 reads
 * I-JSON): a key named twice, an integer literal no double holds exactly,
 * a number beyond the largest double and anything not JSON are refused.
 * JSON.parse keeps the last of two keys and rounds integers.
 */
function readJsonText(text) {
    let i = 0;
    const fail = why => { throw new CanonicalJsonError(`${why} at ${i}`); };
    const ws = () => { while (i < text.length && ' \t\n\r'.includes(text[i])) i++; };
    function value() {
        ws();
        const c = text[i];
        if (c === '{') return object();
        if (c === '[') return array();
        if (c === '"') return string();
        if (text.startsWith('true', i)) { i += 4; return true; }
        if (text.startsWith('false', i)) { i += 5; return false; }
        if (text.startsWith('null', i)) { i += 4; return null; }
        return number();
    }
    function object() {
        i++;
        const out = {};
        const seen = new Set();
        ws();
        if (text[i] === '}') { i++; return out; }
        for (;;) {
            ws();
            if (text[i] !== '"') fail('key expected');
            const key = string();
            if (seen.has(key)) fail('duplicate key');
            seen.add(key);
            ws();
            if (text[i++] !== ':') fail('colon expected');
            Object.defineProperty(out, key, { value: value(), enumerable: true, writable: true, configurable: true });
            ws();
            if (text[i] === ',') { i++; continue; }
            if (text[i] === '}') { i++; return out; }
            fail('object not closed');
        }
    }
    function array() {
        i++;
        const out = [];
        ws();
        if (text[i] === ']') { i++; return out; }
        for (;;) {
            out.push(value());
            ws();
            if (text[i] === ',') { i++; continue; }
            if (text[i] === ']') { i++; return out; }
            fail('array not closed');
        }
    }
    function string() {
        const match = /^"(?:[^"\\\u0000-\u001f]|\\(?:["\\/bfnrt]|u[0-9a-fA-F]{4}))*"/.exec(text.slice(i));
        if (!match) fail('bad string');
        i += match[0].length;
        return JSON.parse(match[0]);
    }
    function number() {
        const match = /^-?(?:0|[1-9]\d*)(\.\d+)?([eE][+-]?\d+)?/.exec(text.slice(i));
        if (!match) fail('not JSON');
        i += match[0].length;
        const n = Number(match[0]);
        if (!Number.isFinite(n)) fail('beyond the largest double');
        if (!match[1] && !match[2] && BigInt(match[0]) !== BigInt(n)) fail('inexact integer');
        return n;
    }
    const out = value();
    ws();
    if (i !== text.length) fail('trailing text');
    return out;
}

const textOf = v => v.json !== undefined ? v.json : v.json_parts.map(([part, times]) => part.repeat(times)).join('');

test('canonical encoding: the shared vectors encode', () => {
    for (const vector of ENCODING.encodes) {
        const canonical = canonicalJson(readJsonText(textOf(vector)));
        assert.equal(canonical, vector.canonical, vector.name);
        assert.equal('sha256:' + crypto.createHash('sha256').update(canonical, 'utf8').digest('hex'),
            vector.proof_ref, vector.name);
    }
});

test('canonical encoding: the shared vectors are refused', () => {
    for (const vector of ENCODING.refuses) {
        assert.throws(() => canonicalJson(readJsonText(textOf(vector))), CanonicalJsonError, vector.name);
    }
});

function documentProofRef(text) {
    let doc;
    try { doc = readJsonText(text); } catch (e) { return null; }
    const isObj = v => v !== null && typeof v === 'object' && !Array.isArray(v);
    if (!isObj(doc) || !isObj(doc.object) || !isObj(doc.context) || !isObj(doc.context.evidence)) return null;
    if (!Object.prototype.hasOwnProperty.call(doc.object, 'formal_statement')) return null;
    const evidence = {};
    for (const key of Object.keys(doc.context.evidence)) {
        if (key !== 'proof_ref') evidence[key] = doc.context.evidence[key];
    }
    try {
        return sha256Ref({ formal_statement: doc.object.formal_statement, context: { ...doc.context, evidence } });
    } catch (e) {
        return null;
    }
}

test('documents: the shared proof_ref vectors', () => {
    for (const vector of DOCUMENTS.documents) {
        const computed = documentProofRef(textOf(vector));
        if (vector.proof_ref.refused) assert.equal(computed, null, vector.name);
        else assert.equal(computed, vector.proof_ref.value, vector.name);
    }
});

test('canonical encoding refuses what JSON cannot hold', () => {
    class Sub extends Array {}
    const holed = [1, , 3]; // eslint-disable-line no-sparse-arrays
    const accessor = Object.defineProperty({}, 'a', { get: () => 1, enumerable: true });
    let deep = [];
    for (let i = 0; i < 200; i++) deep = [deep];
    for (const value of [Number.NaN, Infinity, -Infinity, undefined, 1n, () => 1, Symbol('s'), new Date(0),
        new Map(), Buffer.from('x'), '\ud800', 'a\udc00', { '\ud800': 1 }, holed, Sub.from([1]),
        accessor, { [Symbol('k')]: 1 }, deep,
        Object.defineProperty({ a: 1 }, 'currency', { value: 'USD', enumerable: false })]) {
        assert.throws(() => canonicalJson(value), CanonicalJsonError, String(typeof value));
    }
    assert.equal(canonicalJson(-0), '0');
    assert.equal(canonicalJson(Object.create(null)), '{}');
    assert.equal(canonicalJson('\ud83d\ude00'), '"\ud83d\ude00"');
});

/** The document is whole and keeps the spec's verdict invariants. */
function checkDocument(document) {
    assert.equal(document.spec_version, '1.0');
    assert.deepEqual(new Set(Object.keys(document)), new Set(['context', 'object', 'spec_version', 'verdict']));
    const proofRef = document.context.evidence.proof_ref;
    if (document.verdict === 'VERIFIED') {
        assert.equal(proofRef, documentProofRef(JSON.stringify(document)));
    } else {
        assert.ok(['UNVERIFIABLE', 'BLOCKED'].includes(document.verdict));
        assert.equal(proofRef, null);
        assert.equal(document.context.decision.admission, 'DENY');
    }
    return document;
}

const options = o => ({
    amountFormat: o.amount_format, specVersion: o.spec_version, roundingMode: o.rounding_mode,
});

test('parity: the Python verifier and Express agree on every shared case', () => {
    for (const c of PARITY.cases) {
        const result = m.verifyCheckoutLocally(c.checkout, options(c.options));
        const document = checkDocument(m.toVerificationContext(result));
        const e = c.expected;
        assert.equal(result.checkoutHash, e.checkout_hash, c.name);
        assert.equal(result.status, e.status, c.name);
        assert.equal(document.verdict, e.verdict, c.name);
        assert.equal(document.context.decision.admission, e.admission, c.name);
        assert.equal(document.object.formal_statement, e.formal_statement, c.name);
        assert.deepEqual(document.context.interpretation, e.interpretation, c.name);
        assert.equal(document.context.proof.outcome_treatment, e.outcome_treatment, c.name);
        assert.equal(document.context.evidence.evidence.checkout_hash, e.checkout_hash, c.name);
        assert.equal(document.context.proof.verifier, 'qwed-ucp');
        assert.equal(document.context.proof.verifier_version, version);
        assert.deepEqual(result.details.map(d => ({ guard: d.guard, status: d.status })), e.guards, c.name);
        // The whole document, proof_ref included, as the Python verifier writes it.
        assert.deepEqual(document, e.document, c.name);
        assert.equal(canonicalJson(document), canonicalJson(e.document), c.name);
    }
});

test('parity: the guards are the Python verifier\'s, in its order', () => {
    const { GUARDS } = require('./verification-context');
    assert.deepEqual(GUARDS, ['Money Guard', 'State Guard', 'Structure Guard', 'Line Items Guard']);
    const result = verifiedResult();
    assert.deepEqual(result.details.map(d => d.guard), GUARDS);
    assert.deepEqual(m.toVerificationContext(result).context.proof.configuration.guards, GUARDS);
    assert.ok(!('implementation' in m.toVerificationContext(result).context.proof.configuration));
});

test('the document is exported from the package entry', () => {
    assert.equal(index.toVerificationContext, m.toVerificationContext);
});

const VERIFIED_CASE = PARITY.cases.find(c => c.name === 'minor, verified');
const verifiedResult = () => m.verifyCheckoutLocally(structuredClone(VERIFIED_CASE.checkout));

test('an inconsistent result is never admitted', () => {
    const tampers = {
        'guard failed': r => { r.details[1].status = 'FAILED'; r.details[1].verified = false; },
        'guard renamed': r => { r.details[2].guard = 'Structure guard'; },
        'the Currency Guard in place of Structure': r => { r.details[2].guard = 'Currency Guard'; },
        'guards reordered': r => { r.details.unshift(r.details.splice(2, 1)[0]); },
        'guard dropped': r => { r.details.pop(); },
        'guard verified truthy': r => { r.details[0].verified = 1; },
        'failed guard verified not boolean': r => {
            r.details[1].status = 'FAILED'; r.details[1].verified = 'no';
            r.status = 'FAILED'; r.verified = false;
        },
        'failed guard verified missing': r => {
            r.details[1].status = 'FAILED'; delete r.details[1].verified;
            r.status = 'FAILED'; r.verified = false;
        },
        'verified false': r => { r.verified = false; },
        'verified string': r => { r.verified = 'true'; },
        'status lowercase': r => { r.status = 'verified'; },
        'status inherited': r => { delete r.status; Object.setPrototypeOf(r, { status: 'VERIFIED' }); },
        'other version': r => { r.context = { ...r.context, qwed_ucp_version: '0.6.0' }; },
        'extra context key': r => { r.context = { ...r.context, extra: 1 }; },
        'keys glued with commas': r => {
            r.context = {
                'amount_format,qwed_ucp_version': r.context.amount_format,
                'rounding_mode,spec_version': r.context.rounding_mode,
            };
        },
        'unknown format': r => { r.context = { ...r.context, amount_format: 'MINOR' }; },
        'decimal with a spec version': r => { r.context = { ...r.context, amount_format: 'decimal' }; },
        'no hash': r => { r.checkoutHash = null; },
        'hash uppercase': r => { r.checkoutHash = r.checkoutHash.toUpperCase().replace('SHA256', 'sha256'); },
        'hash with newline': r => { r.checkoutHash += '\n'; },
        'hash short': r => { r.checkoutHash = r.checkoutHash.slice(0, -1); },
    };
    for (const [name, tamper] of Object.entries(tampers)) {
        const result = verifiedResult();
        tamper(result);
        const document = checkDocument(m.toVerificationContext(result));
        assert.equal(document.verdict, 'BLOCKED', name);
        assert.equal(document.context.decision.admission, 'DENY', name);
    }
});

test('toVerificationContext never throws', () => {
    const hostile = new Proxy({}, { get() { throw new Error('boom'); }, getPrototypeOf() { throw new Error('boom'); } });
    for (const value of [undefined, null, 1, 'VERIFIED', [], { verified: true, status: 'VERIFIED' }, hostile]) {
        const document = checkDocument(m.toVerificationContext(value));
        assert.equal(document.verdict, 'BLOCKED');
    }
});

test('a value that holds itself twice is refused promptly', () => {
    // In a child process with a deadline, so a regression fails this test
    // instead of hanging the suite.
    const { spawnSync } = require('node:child_process');
    const script = `
        const { checkoutRef, CanonicalJsonError } = require('./canonical');
        const looped = [];
        looped.push(looped, looped);
        const loopedObject = {};
        loopedObject.a = loopedObject;
        loopedObject.b = loopedObject;
        for (const value of [looped, loopedObject, { note: looped }]) {
            try { checkoutRef(value); } catch (e) { if (e instanceof CanonicalJsonError) continue; throw e; }
            throw new Error('not refused');
        }`;
    const done = spawnSync(process.execPath, ['-e', script], { cwd: __dirname, timeout: 30000, encoding: 'utf8' });
    assert.equal(done.error, undefined, 'did not finish within 30 seconds');
    assert.equal(done.status, 0, done.stderr);
});

test('a number beyond 2**53 is not hashed, the bound itself is', () => {
    for (const note of [2 ** 53 + 2, -(2 ** 53 + 2), 1000000000000000128, 1e300]) {
        const checkout = structuredClone(VERIFIED_CASE.checkout);
        checkout.note = note;
        assert.equal(m.verifyCheckoutLocally(checkout).checkoutHash, null, String(note));
    }
    const hidden = [1, 2];
    Object.defineProperty(hidden, 1, { value: 2 ** 60, enumerable: false });
    const checkout = structuredClone(VERIFIED_CASE.checkout);
    checkout.note = hidden;
    assert.equal(m.verifyCheckoutLocally(checkout).checkoutHash, null, 'non-enumerable array slot');
    for (const note of [2 ** 53, -(2 ** 53), 2 ** 53 - 1]) {
        const checkout = structuredClone(VERIFIED_CASE.checkout);
        checkout.note = note;
        assert.notEqual(m.verifyCheckoutLocally(checkout).checkoutHash, null, String(note));
    }
});

test('a member hidden from the hash is not admitted', () => {
    const checkout = structuredClone(VERIFIED_CASE.checkout);
    Object.defineProperty(checkout, 'currency', { value: 'USD', enumerable: false });
    const result = m.verifyCheckoutLocally(checkout);
    assert.equal(result.checkoutHash, null);
    assert.equal(m.toVerificationContext(result).verdict, 'BLOCKED');
});

test('a checkout without a canonical encoding is BLOCKED', () => {
    for (const note of [Number.NaN, Infinity, '\ud800', 1n]) {
        const checkout = structuredClone(VERIFIED_CASE.checkout);
        checkout.note = note;
        const result = m.verifyCheckoutLocally(checkout);
        assert.equal(result.checkoutHash, null);
        assert.equal(m.toVerificationContext(result).verdict, 'BLOCKED');
    }
});

test('no error text or checkout value is copied into the document', () => {
    const checkout = structuredClone(VERIFIED_CASE.checkout);
    checkout.line_items[0].id = 'SECRET-LINE-ID';
    checkout.totals[2].amount = 10826;
    const text = JSON.stringify(m.toVerificationContext(m.verifyCheckoutLocally(checkout)));
    assert.ok(!text.includes('SECRET-LINE-ID'));
    assert.ok(!text.includes('10826'));
});

test('emit the documents for the Python test', { skip: !process.env.QWED_UCP_EMIT_DOCUMENTS }, () => {
    const out = PARITY.cases.map(c => m.toVerificationContext(m.verifyCheckoutLocally(c.checkout, options(c.options))));
    fs.writeFileSync(process.env.QWED_UCP_EMIT_DOCUMENTS, JSON.stringify(out));
});

const VARIANTS = {
    case: v => v.toUpperCase(),
    'trailing space': v => v + ' ',
    'leading tab': v => '\t' + v,
    'trailing newline': v => v + '\n',
    'zero-width space': v => v.slice(0, 1) + '\u200b' + v.slice(1),
    'Cyrillic look-alike': v => v.replaceAll('a', '\u0430').replaceAll('e', '\u0435').replaceAll('o', '\u043e'),
    fullwidth: v => v.replace(/[!-~]/g, c => String.fromCodePoint(c.codePointAt(0) + 0xfee0)),
    'underscore for space': v => v.replace(/[ -]/g, '_'),
    'hyphen for underscore': v => v.replaceAll('_', '-'),
    glued: v => v.replace(/[ _]/g, ''),
    'one character short': v => v.slice(0, -1),
    empty: () => '',
};

test('adversarial variants of every value the admission reads are never admitted', () => {
    const admitted = mutate => {
        const result = verifiedResult();
        mutate(result);
        return checkDocument(m.toVerificationContext(result)).context.decision.admission === 'ADMIT';
    };
    assert.equal(admitted(() => {}), true);
    for (const [name, variant] of Object.entries(VARIANTS)) {
        for (const field of ['amount_format', 'spec_version', 'rounding_mode', 'qwed_ucp_version']) {
            const original = verifiedResult().context[field];
            if (variant(original) === original) continue;
            assert.equal(admitted(r => { r.context = { ...r.context, [field]: variant(original) }; }), false,
                `${field} ${name}`);
        }
        for (let i = 0; i < 4; i++) {
            const original = verifiedResult().details[i].guard;
            if (variant(original) === original) continue;
            assert.equal(admitted(r => { r.details[i].guard = variant(original); }), false, `guard ${i} ${name}`);
        }
        const hash = verifiedResult().checkoutHash;
        if (variant(hash) !== hash) {
            assert.equal(admitted(r => { r.checkoutHash = variant(hash); }), false, `hash ${name}`);
        }
    }
    for (const value of [1, 'true', 'True', null, {}]) {
        assert.equal(admitted(r => { r.verified = value; }), false, `verified ${JSON.stringify(value)}`);
    }
});

test('equal JSON values hash alike, other values apart', () => {
    const base = VERIFIED_CASE.checkout;
    const reordered = Object.fromEntries(Object.entries(base).reverse());
    assert.equal(sha256Ref(reordered), sha256Ref(base));
    assert.equal(sha256Ref({ a: -0 }), sha256Ref({ a: 0 }));
    for (const other of [{ ...base, currency: 'usd' }, { ...base, currency: 'USD ' }, { ...base, currency: '\uff35SD' },
        { ...base, id: 'chk-1' }, { ...base, note: null }, { ...base, id: 'caf\u00e9' }, { ...base, id: 'cafe\u0301' }]) {
        assert.notEqual(sha256Ref(other), sha256Ref(base));
    }
    assert.notEqual(sha256Ref({ id: 'caf\u00e9' }), sha256Ref({ id: 'cafe\u0301' }));
});
