/**
 * The canonical JSON encoding of the QWED Verification Context, as
 * src/qwed_ucp/canonical.py: qwed-verification spec v1.0 section 3.3
 * (RFC 8785). UTF-8, keys sorted by UTF-16 code units (JavaScript's own
 * string order), no whitespace, numbers as Number.prototype.toString writes
 * them. A proof_ref and a checkout's hash are SHA-256 of this encoding.
 *
 * Takes plain JSON values only (null, booleans, finite numbers, strings,
 * arrays, and objects whose prototype is Object.prototype or null, with own
 * enumerable data properties) and throws CanonicalJsonError for anything else, for a
 * lone UTF-16 surrogate, and for nesting deeper than 64.
 *
 * Tested against qwed-verification's shared vectors (test-context.js).
 */

'use strict';

const crypto = require('node:crypto');

const MAX_DEPTH = 64;

class CanonicalJsonError extends Error {
    constructor(message) {
        super(message);
        this.name = 'CanonicalJsonError';
    }
}

// Object keys sort by UTF-16 code units, as RFC 8785 requires: the order
// JavaScript's < and > give strings. Not localeCompare, which sorts by
// locale and would give another encoding.
function byCodeUnits(a, b) {
    if (a < b) return -1;
    return a > b ? 1 : 0;
}

function string(value) {
    if (typeof value !== 'string') {
        throw new CanonicalJsonError('only strings are written as JSON strings');
    }
    // for...of steps by code point: a pair is one character beyond U+FFFF,
    // so a code point in the surrogate range is a lone surrogate.
    for (const character of value) {
        const point = character.codePointAt(0);
        if (point >= 0xd800 && point <= 0xdfff) {
            throw new CanonicalJsonError('a string holds a lone UTF-16 surrogate');
        }
    }
    // JSON.stringify escapes what RFC 8785 escapes: '"', '\\' and characters
    // below U+0020 (as \b \t \n \f \r or \u00xx, lowercase).
    return JSON.stringify(value);
}

function number(value) {
    if (!Number.isFinite(value)) {
        throw new CanonicalJsonError('NaN and infinities have no canonical encoding');
    }
    return Object.is(value, -0) ? '0' : String(value);
}

function isPlainObject(value) {
    const proto = Object.getPrototypeOf(value);
    return proto === Object.prototype || proto === null;
}

function encode(value, depth) {
    if (value === null) return 'null';
    switch (typeof value) {
        case 'boolean': return value ? 'true' : 'false';
        case 'number': return number(value);
        case 'string': return string(value);
        case 'object': break;
        default: throw new CanonicalJsonError(`${typeof value} is not a JSON value`);
    }
    if (depth >= MAX_DEPTH) throw new CanonicalJsonError('a value nested too deeply');
    return Array.isArray(value) ? encodeArray(value, depth) : encodeObject(value, depth);
}

function encodeArray(value, depth) {
    if (Object.getPrototypeOf(value) !== Array.prototype) {
        throw new CanonicalJsonError('an array subclass is not a JSON value');
    }
    const items = [];
    for (let i = 0; i < value.length; i++) {
        const desc = Object.getOwnPropertyDescriptor(value, i);
        if (!desc || !('value' in desc)) throw new CanonicalJsonError('an array with a hole or an accessor');
        items.push(encode(desc.value, depth + 1));
    }
    return '[' + items.join(',') + ']';
}

function encodeObject(value, depth) {
    if (!isPlainObject(value)) {
        throw new CanonicalJsonError('only plain objects are JSON values');
    }
    if (Object.getOwnPropertySymbols(value).length) {
        throw new CanonicalJsonError('an object with symbol keys');
    }
    const keys = Object.keys(value).sort(byCodeUnits);
    // A member the encoding would skip (not enumerable) is still one a
    // guard can read: refuse it rather than hash less than was verified.
    if (Object.getOwnPropertyNames(value).length !== keys.length) {
        throw new CanonicalJsonError('an object with a non-enumerable member');
    }
    const members = keys.map(key => {
        const desc = Object.getOwnPropertyDescriptor(value, key);
        if (!('value' in desc)) throw new CanonicalJsonError('an object with an accessor property');
        return string(key) + ':' + encode(desc.value, depth + 1);
    });
    return '{' + members.join(',') + '}';
}

/** `value` in the canonical encoding, or a CanonicalJsonError. */
function canonicalJson(value) {
    return encode(value, 0);
}

// Beyond +-2**53 a whole number has several readings (see
// src/qwed_ucp/canonical.py): a checkout's hash refuses those numbers.
const LARGEST_EXACT_INTEGER = 2 ** 53;

function checkCheckoutNumbers(value, depth) {
    if (typeof value === 'number') {
        if (Math.abs(value) > LARGEST_EXACT_INTEGER) {
            throw new CanonicalJsonError('a number beyond +-2**53, which the guards may read otherwise');
        }
    } else if (value !== null && typeof value === 'object') {
        // Refuse at the encoder's depth limit rather than stop there: a value
        // that refers to itself twice (a = []; a.push(a, a)) would otherwise
        // be walked down every branch, 2**64 paths.
        if (depth >= MAX_DEPTH) throw new CanonicalJsonError('a value nested too deeply');
        for (const member of membersOf(value)) checkCheckoutNumbers(member, depth + 1);
    }
}

/** The values the encoder writes for a container: every index slot of an
 * array, enumerable or not, or an object's enumerable members, one at a
 * time. */
function* membersOf(value) {
    if (!Array.isArray(value)) {
        for (const key of Object.keys(value)) yield value[key];
        return;
    }
    for (let i = 0; i < value.length; i++) {
        const desc = Object.getOwnPropertyDescriptor(value, i);
        if (desc && 'value' in desc) yield desc.value;
    }
}

/** A checkout's hash: sha256Ref, refusing any number beyond +-2**53. */
function checkoutRef(checkout) {
    checkCheckoutNumbers(checkout, 0);
    return sha256Ref(checkout);
}

/** "sha256:" and the hex SHA-256 of `value`'s canonical encoding. */
function sha256Ref(value) {
    return 'sha256:' + crypto.createHash('sha256').update(canonicalJson(value), 'utf8').digest('hex');
}

module.exports = { CanonicalJsonError, canonicalJson, sha256Ref, checkoutRef };
