/**
 * QWED-UCP Express.js Middleware
 * 
 * Verify UCP transactions in Express.js applications.
 * This is a reference implementation that can be used with the QWED-UCP Python API.
 * 
 * Usage:
 *   const { createQWEDUCPMiddleware } = require('qwed-ucp');
 *   app.use(express.json());
 *   app.use(createQWEDUCPMiddleware());
 */

const DEFAULT_VERIFY_PATHS = ['/checkout', '/checkout-sessions', '/payment', '/cart'];
const DEFAULT_VERIFY_METHODS = ['POST', 'PUT', 'PATCH'];
const PACKAGE_VERSION = require('./package.json').version;
const { checkoutRef } = require('./canonical');
const { toVerificationContext } = require('./verification-context');

/**
 * Create QWED-UCP verification middleware for Express.js
 * 
 * A request is verified when one of `verifyPaths` occurs anywhere in its
 * full path (`req.originalUrl`, so mounting under a prefix changes nothing),
 * compared without case, compatibility forms or format characters.
 *
 * @param {Object} options - Configuration options
 * @param {string[]} options.verifyPaths - Path fragments to verify
 *   (default: ['/checkout', '/checkout-sessions', '/payment', '/cart'])
 * @param {string[]} options.verifyMethods - Methods to verify (default: ['POST', 'PUT', 'PATCH'])
 * @param {boolean} options.blockOnFailure - Block request on verification failure (default: true).
 *   false lets failed checkouts reach the handler and needs acknowledgeFailOpen: true.
 * @param {boolean} options.acknowledgeFailOpen - Required (exactly true) with blockOnFailure: false
 * @param {Function} options.onVerified - Callback when verified successfully
 * @param {Function} options.onFailed - Callback when verification fails
 * @param {string} options.amountFormat - 'minor' (default: integer minor units,
 *   as UCP defines them) or 'decimal' (the format before 0.7.0)
 * @param {string} options.specVersion - UCP version read in the minor format
 *   (default '2026-08-25')
 * @param {string} options.roundingMode - 'half_up' (default), 'half_even',
 *   'down' or 'up'
 */
function createQWEDUCPMiddleware(options = {}) {
    const {
        blockOnFailure = true,
        acknowledgeFailOpen = false,
        onVerified = null,
        onFailed = null,
    } = options;
    const verifyPaths = listOption(options.verifyPaths, 'verifyPaths', DEFAULT_VERIFY_PATHS);
    const verifyMethods = listOption(options.verifyMethods, 'verifyMethods', DEFAULT_VERIFY_METHODS);
    // Read (and checked) here; its deprecation warning waits for every other
    // option below, so a configuration that throws uses none of it up.
    const context = readContext(options);

    if (typeof blockOnFailure !== 'boolean') {
        throw new TypeError('blockOnFailure must be a boolean');
    }
    if (!blockOnFailure) {
        if (acknowledgeFailOpen !== true) {
            throw new Error(
                'blockOnFailure: false passes checkouts that fail verification to the handler; ' +
                'pass acknowledgeFailOpen: true to run that way'
            );
        }
        console.warn('QWED-UCP middleware runs fail-open (blockOnFailure: false): ' +
            'checkouts that fail verification reach the handler');
    }

    const pathForms = new Set(verifyPaths.flatMap(forms));
    const methods = new Set(verifyMethods.map(m => m.toUpperCase()));
    warnIfDecimal(context);

    return async function qwedUCPMiddleware(req, res, next) {
        if (!shouldVerifyRequest(req, methods, pathForms)) {
            return next();
        }

        if (rejectUnparseableBody(req, res, context)) return;

        try {
            const result = verifyCheckoutLocally(req.body, context);
            res.set('X-QWED-Verified', result.verified.toString());
            res.set('X-QWED-Guards-Passed', result.guardsPassed.toString());

            if (result.verified) {
                invokeCallback(onVerified, result, req, 'onVerified');
                return next();
            }

            res.set('X-QWED-Error', result.error || 'Verification failed');
            invokeCallback(onFailed, result, req, 'onFailed');

            if (blockOnFailure) {
                return res.status(422).json({
                    error: 'QWED-UCP Verification Failed',
                    message: result.error,
                    code: 'VERIFICATION_FAILED',
                    context: result.context,
                    details: result.details
                });
            }

            console.warn(passedOnMessage(req.method, safeOriginalUrl(req), result.error));
            return next();
        } catch (error) {
            console.error('QWED-UCP Middleware Error:', error);
            res.set('X-QWED-Verified', 'false');
            res.set('X-QWED-Error', 'Internal verification error');

            return res.status(500).json({
                error: 'QWED-UCP Verification Failed',
                message: 'Internal verification error: verification could not be completed',
                code: 'INTERNAL_VERIFICATION_ERROR',
                context: contextRecord(context)
            });
        }
    };
}

function listOption(value, name, fallback) {
    if (value === undefined || value === null) return fallback;
    // A bare string would be read one character at a time.
    if (!Array.isArray(value) && !(value instanceof Set)) {
        throw new TypeError(`${name} must be an array of strings`);
    }
    const list = [...value];
    if (!list.every(item => typeof item === 'string')) {
        throw new TypeError(`${name} must contain only strings`);
    }
    return list.length ? list : fallback;
}

/**
 * The spellings of `text` the gate compares: as given, and folded (format
 * characters removed, NFKD, case removed). NFKD rather than NFKC: composition
 * would join a combining mark to the letter before it and hide "/checkout"
 * in "/checkout\u0307". A match in any form verifies the request.
 */
function forms(text) {
    const stripped = text.replace(/\p{Cf}/gu, '').normalize('NFKD');
    return [text, stripped.toLowerCase(), stripped.toUpperCase().toLowerCase()];
}

function decodeSequence(seq) {
    try {
        return decodeURIComponent(seq);
    } catch (error) {
        return seq;
    }
}

function decoded(text) {
    try {
        return decodeURIComponent(text);
    } catch (error) {
        // Malformed escapes: decode the valid UTF-8 sequences one by one.
        return text.replace(/(?:%[0-9a-fA-F]{2})+/g, decodeSequence);
    }
}

function safeOriginalUrl(req) {
    try {
        return String(req.originalUrl);
    } catch (error) {
        return '<unreadable>';
    }
}

/** The fail-open log line; values are JSON-escaped so none can start a new line. */
function passedOnMessage(method, url, error) {
    return 'QWED-UCP: checkout did not verify and was passed on (blockOnFailure: false): ' +
        JSON.stringify([method, url, error]);
}

/**
 * The path of a request target: the query removed, and for an absolute-form
 * target (http://host/path) the scheme and host too, so a host name such as
 * checkout.example is never read as a path.
 */
function pathOf(url) {
    return String(url).split('?')[0].replace(/^[a-z][a-z0-9+.-]*:\/\/[^/]*/i, '');
}

/**
 * Every spelling of the request path the gate checks. Express rewrites
 * `req.url` and `req.path` relative to the prefix a middleware is mounted at
 * (under app.use('/checkout', ...) req.path is '/'), so the full
 * `req.originalUrl` is checked, with `baseUrl + path` and the relative path
 * as well: the gate never sees less than it did. Each is checked raw and
 * percent-decoded. Throws when the request cannot be read.
 */
function requestPaths(req) {
    const candidates = [pathOf(req.originalUrl), pathOf(req.url), `${req.baseUrl || ''}${req.path || ''}`, req.path || ''];
    const all = new Set();
    for (const candidate of candidates) {
        for (const spelling of [candidate, decoded(candidate)]) {
            for (const form of forms(spelling)) all.add(form);
        }
    }
    return all;
}

function shouldVerifyRequest(req, methods, paths) {
    const methodSet = methods instanceof Set ? methods : new Set([...methods].map(m => String(m).toUpperCase()));
    const pathForms = paths instanceof Set ? paths : new Set([...paths].flatMap(p => forms(String(p))));
    if (!methodSet.has(String(req.method).toUpperCase())) return false;
    let requested;
    try {
        requested = requestPaths(req);
    } catch (error) {
        // A path the gate cannot read is verified, never waved through.
        console.warn('QWED-UCP: request path could not be read; verifying the request:', JSON.stringify(String(error)));
        return true;
    }
    for (const path of requested) {
        for (const fragment of pathForms) {
            if (path.includes(fragment)) return true;
        }
    }
    return false;
}

function rejectUnparseableBody(req, res, context) {
    if (req.is('application/json') && req.body && typeof req.body === 'object' && !Array.isArray(req.body)) {
        return false;
    }
    res.set('X-QWED-Verified', 'false');
    res.set('X-QWED-Error', 'Empty or non-JSON body: cannot verify');
    res.status(422).json({
        error: 'QWED-UCP Verification Failed',
        message: 'Empty or non-JSON request body: cannot verify unparseable payload',
        code: 'UNPARSEABLE_REQUEST',
        context: contextRecord(context)
    });
    return true;
}

function invokeCallback(cb, result, req, name) {
    if (!cb) return;
    Promise.resolve()
        .then(() => cb(result, req))
        .catch(e => {
            console.error(`QWED-UCP ${name} callback error:`, e);
        });
}

/**
 * Verify checkout data locally using JavaScript guards
 * This provides basic verification without needing the Python API
 *
 * @param {Object} checkout - The checkout object
 * @param {Object} options - { amountFormat, specVersion, roundingMode }, as
 *   for createQWEDUCPMiddleware
 */
function verifyCheckoutLocally(checkout, options) {
    const context = makeContext(options);
    const result = {
        verified: true,
        status: VERIFIED,
        guardsPassed: 0,
        guardsFailed: 0,
        details: [],
        error: null,
        context: contextRecord(context),
    };

    // The guards UCPVerifier.verify_checkout runs, in its order, so both
    // write the same Verification Context document.
    // Guard 1: Totals Math
    const mathResult = verifyTotalsMath(checkout, context);
    addGuardResult(result, 'Money Guard', mathResult);

    // Guard 2: State Machine
    const stateResult = verifyState(checkout, context);
    addGuardResult(result, 'State Guard', stateResult);

    // Guard 3: Structure (the money fields of the UCP checkout schema)
    addGuardResult(result, 'Structure Guard', verifyStructure(checkout, context));

    // Guard 4: Line Items
    const lineItemsResult = verifyLineItems(checkout, context);
    addGuardResult(result, 'Line Items Guard', lineItemsResult);

    // "sha256:" and the SHA-256 of the checkout's canonical JSON (RFC 8785),
    // as the Python verifier records it; null when the checkout has no
    // canonical encoding. toVerificationContext(result) names it.
    result.checkoutHash = checkoutHash(checkout);
    return result;
}

function checkoutHash(checkout) {
    try {
        return checkoutRef(checkout);
    } catch (error) {
        return null;
    }
}

function addGuardResult(result, name, guardResult) {
    // The most severe verdict wins, as the Python aggregate_status.
    let status = FAILED;
    if (guardResult.verified) status = VERIFIED;
    else if (guardResult.status === UNVERIFIABLE) status = UNVERIFIABLE;
    if (SEVERITY.indexOf(status) < SEVERITY.indexOf(result.status)) result.status = status;
    if (guardResult.verified) {
        result.guardsPassed++;
    } else {
        result.guardsFailed++;
        result.verified = false;
        if (!result.error) {
            result.error = guardResult.error;
        }
    }
    result.details.push({
        guard: name,
        verified: guardResult.verified,
        status,
        error: guardResult.error
    });
}

// The reading context: how a checkout's amounts are read, as
// src/qwed_ucp/context.py. It comes from the integrator's options, never from
// the checkout; an option with a value not listed here throws.
const AMOUNT_FORMATS = ['minor', 'decimal'];
// The decimal format is deprecated since 0.8.0 and is to be removed in 1.0.0,
// as in the Python ReadingContext. Warned once per process, however many
// copies of this package are loaded (the flag is a registered symbol on
// globalThis, shared by every copy); the verdicts do not change.
const DECIMAL_DEPRECATION = "amountFormat: 'decimal' is deprecated since qwed-ucp 0.8.0 and is to be "
    + "removed in 1.0.0: send amounts in minor units, as UCP defines them (amountFormat: 'minor', the default)";
const DECIMAL_WARNED = Symbol.for('qwed-ucp.decimal-format-deprecation-warned');
const SPEC_VERSIONS = ['2026-04-08', '2026-08-25'];
const DEFAULT_SPEC_VERSION = '2026-08-25';
const ROUNDING_MODES = ['half_up', 'half_even', 'down', 'up'];
const CONTEXT = Symbol('qwed-ucp context');

function choice(name, value, allowed, fallback) {
    if (value === undefined || value === null) return fallback;
    if (typeof value !== 'string' || !allowed.includes(value)) {
        throw new TypeError(`${name} must be one of ${allowed.join(', ')}, got ${describe(value)}`);
    }
    return value;
}

/**
 * A frozen context from { amountFormat, specVersion, roundingMode } (or a
 * context), with the decimal format's deprecation warning. For the guards and
 * verifyCheckoutLocally, which check nothing else before they use it.
 */
function makeContext(options) {
    if (options !== undefined && options !== null && options[CONTEXT]) return options;
    const context = readContext(options);
    warnIfDecimal(context);
    return context;
}

/** The context alone, checked but without the warning (see createQWEDUCPMiddleware). */
function readContext(options) {
    if (options === undefined || options === null) options = {};
    if (options[CONTEXT]) return options;
    if (typeof options !== 'object') throw new TypeError('options must be an object');
    const amountFormat = choice('amountFormat', options.amountFormat, AMOUNT_FORMATS, 'minor');
    return Object.freeze({
        [CONTEXT]: true,
        amountFormat,
        specVersion: choice('specVersion', options.specVersion, SPEC_VERSIONS, DEFAULT_SPEC_VERSION),
        roundingMode: choice('roundingMode', options.roundingMode, ROUNDING_MODES, 'half_up'),
        minor: amountFormat === 'minor',
    });
}

/**
 * The decimal format's deprecation warning, once per process. Called only
 * with a context every option of the caller has passed, as in Python: a call
 * that throws must not use up the one warning.
 */
function warnIfDecimal(context) {
    if (context.amountFormat === 'decimal' && !globalThis[DECIMAL_WARNED]) {
        globalThis[DECIMAL_WARNED] = true;
        process.emitWarning(DECIMAL_DEPRECATION, { type: 'DeprecationWarning', code: 'QWED_UCP_DECIMAL_FORMAT' });
    }
}

/** The context as results record it, as the Python ReadingContext.as_dict(). */
function contextRecord(context) {
    return {
        amount_format: context.amountFormat,
        spec_version: context.minor ? context.specVersion : null,
        rounding_mode: context.roundingMode,
        qwed_ucp_version: PACKAGE_VERSION,
    };
}

// Currency Guard. verifyCheckoutLocally runs the Structure Guard instead,
// which refuses everything this refuses; kept for callers that use it alone.
function verifyCurrency(checkout) {
    if (!isObject(checkout)) return failed('Checkout must be a JSON object');
    const currency = checkout.currency;

    if (!currency) {
        return failed('Currency is required');
    }

    if (typeof currency !== 'string' || currency.length !== 3) {
        return failed(`Currency must be 3-letter ISO code, got: ${currency}`);
    }

    return passed();
}

// The UCP total types, as the Python MoneyGuard reads them.
const TOTAL_TYPES = new Set(['subtotal', 'discount', 'fulfillment', 'tax', 'fee', 'total']);

// Plain ASCII decimal notation only, as the Python guard's to_amount: no
// spaces, no "_", no hex, no digits from other scripts, no Infinity or NaN.
const AMOUNT_TEXT = /^[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?$/;

// No real amount needs more: a longer text or a larger exponent is refused
// rather than expanded into a huge integer.
const MAX_AMOUNT_TEXT = 64;
const MAX_EXPONENT = 64;

/**
 * Read an amount exactly, as { coef, exp } meaning coef * 10^exp (coef a
 * BigInt), or null when it is not a finite plain decimal. A number goes
 * through String(), so 0.1 is read as "0.1", as the Python guard does.
 */
function parseAmount(value) {
    let text;
    if (typeof value === 'number') {
        if (!Number.isFinite(value)) return null;
        text = String(value);
    } else if (typeof value === 'string') {
        text = value;
    } else {
        return null; // missing, boolean, null, object, array
    }
    if (text.length === 0 || text.length > MAX_AMOUNT_TEXT || !AMOUNT_TEXT.test(text)) {
        return null;
    }
    const match = /^([+-]?)([0-9]*)(?:\.([0-9]*))?(?:[eE]([+-]?[0-9]+))?$/.exec(text);
    const [, sign, whole, fraction = '', exponentText = '0'] = match;
    const exponent = Number(exponentText);
    if (!Number.isSafeInteger(exponent) || Math.abs(exponent) > MAX_EXPONENT) {
        return null;
    }
    const digits = (whole + fraction) || '0';
    const coef = BigInt(digits) * (sign === '-' ? -1n : 1n);
    return { coef, exp: exponent - fraction.length };
}

// A guard's error goes into the X-QWED-Error header, so a caller's text in it
// is cut short and written as printable ASCII: a look-alike or invisible
// letter is shown escaped instead of making the header unsendable.
const MAX_QUOTED = 40;

function quoteForError(text) {
    const cut = text.length > MAX_QUOTED ? `${text.slice(0, MAX_QUOTED)}...` : text;
    return JSON.stringify(cut).replace(/[^\x20-\x7e]/g,
        ch => `\\u${ch.charCodeAt(0).toString(16).padStart(4, '0')}`);
}

/** Express amounts { coef, exp } at one common exponent, as BigInts. */
function alignAmounts(amounts) {
    const exp = Math.min(...amounts.map(a => a.exp));
    return amounts.map(a => a.coef * 10n ** BigInt(a.exp - exp));
}

function formatAmount(value, exp) {
    const negative = value < 0n;
    let digits = (negative ? -value : value).toString();
    if (exp < 0) {
        digits = digits.padStart(-exp + 1, '0');
        digits = `${digits.slice(0, exp)}.${digits.slice(exp)}`;
    } else {
        digits += '0'.repeat(exp);
    }
    return (negative ? '-' : '') + digits;
}

// Guard verdicts, named as the Python TrustStatus values.
const VERIFIED = 'VERIFIED';
const FAILED = 'FAILED';
const UNVERIFIABLE = 'UNVERIFIABLE';
const SEVERITY = [FAILED, UNVERIFIABLE, VERIFIED];

const passed = () => ({ verified: true, status: VERIFIED, error: null });
const failed = error => ({ verified: false, status: FAILED, error });
const unverifiable = error => ({ verified: false, status: UNVERIFIABLE, error });

// ISO 4217 minor units, as src/qwed_ucp/guards/_money.py (List One,
// 2026-09-17), with the non-ISO codes earlier releases accepted.
const MINOR_UNITS = new Map([
    [0, 'BIF CLP DJF GNF ISK JPY KMF KRW PYG RWF UGX UYI VND VUV XAF XOF XPF'],
    [2, 'AED AFN ALL AMD AOA ARS AUD AWG AZN BAM BBD BDT BMD BND BOB BOV BRL ' +
        'BSD BTN BWP BYN BZD CAD CDF CHE CHF CHW CNY COP COU CRC CUP CVE CZK ' +
        'DKK DOP DZD EGP ERN ETB EUR FJD FKP GBP GEL GHS GIP GMD GTQ GYD HKD ' +
        'HNL HTG HUF IDR ILS INR IRR JMD KES KGS KHR KPW KYD KZT LAK LBP LKR ' +
        'LRD LSL MAD MDL MGA MKD MMK MNT MOP MRU MUR MVR MWK MXN MXV MYR MZN ' +
        'NAD NGN NIO NOK NPR NZD PAB PEN PGK PHP PKR PLN QAR RON RSD RUB SAR ' +
        'SBD SCR SDG SEK SGD SHP SLE SOS SRD SSP STN SVC SYP SZL THB TJS TMT ' +
        'TOP TRY TTD TWD TZS UAH USD USN UYU UZS VED VES WST XAD XCD XCG YER ' +
        'ZAR ZMW ZWG'],
    [3, 'BHD IQD JOD KWD LYD OMR TND'],
    [4, 'CLF UYW'],
].flatMap(([units, codes]) => codes.split(' ').map(code => [code, units]))
    .concat([['BTC', 8], ['ETH', 18], ['USDT', 6], ['USDC', 6]]));

const DEFAULT_MINOR_UNITS = 2;

/** Minor units of a currency code (3 or 4 ASCII letters), or null if unknown. */
function minorUnitsFor(code) {
    if (typeof code !== 'string' || !/^[A-Za-z]{3,4}$/.test(code)) return null;
    const units = MINOR_UNITS.get(code.toUpperCase());
    return units === undefined ? null : units;
}

/** A checkout's minor units: 2 when it names no currency, null when unknown. */
function unitsOf(checkout) {
    const currency = checkout.currency;
    return currency === undefined || currency === null ? DEFAULT_MINOR_UNITS : minorUnitsFor(currency);
}

// Exact decimal arithmetic on { coef, exp } amounts.
const ZERO = { coef: 0n, exp: 0 };
const ONE = { coef: 1n, exp: 0 };

function add(a, b) {
    const [x, y] = alignAmounts([a, b]);
    return { coef: x + y, exp: Math.min(a.exp, b.exp) };
}

const sub = (a, b) => add(a, { coef: -b.coef, exp: b.exp });
const mul = (a, b) => ({ coef: a.coef * b.coef, exp: a.exp + b.exp });
const sumOf = amounts => amounts.reduce(add, ZERO);

function cmp(a, b) {
    const [x, y] = alignAmounts([a, b]);
    if (x === y) return 0;
    return x < y ? -1 : 1;
}

const eq = (a, b) => cmp(a, b) === 0;
const show = a => formatAmount(a.coef, a.exp);

/**
 * Round to the given minor units: half up (away from zero on a tie) by
 * default, half even, down (toward zero) or up (away from zero), as the
 * Python round_money.
 */
function roundTo(a, units, mode = 'half_up') {
    if (a.exp >= -units) return a;
    const divisor = 10n ** BigInt(-units - a.exp);
    const negative = a.coef < 0n;
    const abs = negative ? -a.coef : a.coef;
    let q = abs / divisor;
    const twice = 2n * (abs % divisor);
    if ((mode === 'half_up' && twice >= divisor) ||
        (mode === 'half_even' && (twice > divisor || (twice === divisor && q % 2n === 1n))) ||
        (mode === 'up' && twice > 0n)) {
        q += 1n;
    }
    return { coef: negative ? -q : q, exp: -units };
}

/** Decimal places an amount needs, trailing zeros ignored. */
function decimalPlaces(a) {
    let coef = a.coef < 0n ? -a.coef : a.coef;
    if (coef === 0n) return 0;
    let exp = a.exp;
    while (coef % 10n === 0n) {
        coef /= 10n;
        exp += 1;
    }
    return Math.max(0, -exp);
}

const fits = (a, units) => decimalPlaces(a) <= units;

/** A rate as a fraction from 0 to 1 (0.0825 is 8.25%), or null. */
function parseRate(value) {
    const rate = parseAmount(value);
    if (rate === null || cmp(rate, ZERO) < 0 || cmp(rate, ONE) > 0) return null;
    return rate;
}

const isObject = value => value !== null && typeof value === 'object' && !Array.isArray(value);
const own = (obj, key) => (isObject(obj) && Object.prototype.hasOwnProperty.call(obj, key) ? obj[key] : undefined);
const given = (obj, key) => own(obj, key) !== undefined && own(obj, key) !== null;
const describe = value => quoteForError(typeof value === 'string' ? value : jsonText(value));

/** JSON text for a value, or String(value) for one JSON cannot write (a BigInt, a cycle). */
function jsonText(value) {
    try {
        return String(JSON.stringify(value));
    } catch (error) {
        return typeof value === 'bigint' ? `${value}n` : String(value);
    }
}

// The amounts tax may be charged on, by name, as the Python TAX_BASES.
const TAX_BASES = ['subtotal', 'subtotal_after_discount', 'subtotal_after_discount_plus_fulfillment'];

// Money Guard - the Python MoneyGuard, rule for rule (GHSA-g77m). Fails
// closed: a checkout with no totals, without a subtotal or a total, with an
// amount that is missing, negative, not plain decimal text or finer than the
// currency allows, or with a type it does not know or that appears twice, is
// refused. Each non-zero discount, fulfillment, tax and fee is worked out
// again from its basis (see the Python MoneyGuard docstring): one that
// disagrees is FAILED, one with no basis this guard can check is
// UNVERIFIABLE. Rates are fractions from 0 to 1.
//
// That is the decimal format (amountFormat: 'decimal'). The minor format (the
// default) reads amounts as UCP defines them: see verifyTotalsMinor.
function verifyTotalsMath(checkout, options) {
    const context = makeContext(options);
    if (!isObject(checkout)) return failed('Checkout must be a JSON object');
    const version = versionFinding(checkout, context);
    if (version) return version;
    return context.minor ? verifyTotalsMinor(checkout, context) : verifyTotalsDecimal(checkout, context);
}

function verifyTotalsDecimal(checkout, context) {
    const read = readTotals(checkout?.totals);
    if (read.refusal) return read.refusal;
    const amounts = read.amounts;

    const units = unitsOf(checkout);
    if (units === null) {
        return unverifiable(`Unknown currency code: ${describe(checkout.currency)}`);
    }
    const refusal = amountRefusal(amounts, units);
    if (refusal) return refusal;

    const get = type => amounts.get(type) || ZERO;
    const [subtotal, discount, fulfillment, tax, fee, total] =
        ['subtotal', 'discount', 'fulfillment', 'tax', 'fee', 'total'].map(get);

    const findings = [
        ...checkDiscount(checkout, subtotal, discount, units, context),
        ...checkItemised(checkout, 'fulfillment', 'shipping', fulfillment, units),
        ...checkItemised(checkout, 'fee', 'fees', fee, units),
        ...checkTax(checkout, { subtotal, discount, fulfillment, fee, tax }, units, context),
    ];

    // Formula: Total = Subtotal - Discount + Fulfillment + Tax + Fee, worked
    // out exactly and compared exactly, with no tolerance.
    const parts = [subtotal, discount, fulfillment, tax, fee, total];
    const [s, d, f, t, e, declared] = alignAmounts(parts);
    const exp = Math.min(...parts.map(a => a.exp));
    const calculated = s - d + f + t + e;
    if (calculated !== declared) {
        return failed(`Total mismatch: calculated ${formatAmount(calculated, exp)}, declared ${formatAmount(declared, exp)}`);
    }
    return verdictOf(findings);
}

/** { amounts } keyed by lower-case type, or { refusal } for totals that cannot be read. */
function readTotals(totals) {
    if (!Array.isArray(totals) || totals.length === 0) {
        return { refusal: failed("Missing 'totals' array in checkout") };
    }
    const amounts = new Map();
    for (const entry of totals) {
        if (!isObject(entry) || typeof entry.type !== 'string') {
            return { refusal: failed('Each total must be an object with a text type') };
        }
        const type = entry.type.toLowerCase();
        if (!TOTAL_TYPES.has(type)) {
            return { refusal: failed(`Unsupported total type: ${quoteForError(entry.type)}`) };
        }
        if (amounts.has(type)) {
            return { refusal: failed(`Total type ${JSON.stringify(type)} appears more than once`) };
        }
        const amount = parseAmount(entry.amount);
        if (amount === null) {
            return { refusal: failed(`Invalid amount for ${JSON.stringify(type)}: not plain decimal text`) };
        }
        amounts.set(type, amount);
    }
    for (const required of ['subtotal', 'total']) {
        if (!amounts.has(required)) return { refusal: failed(`Missing '${required}' in totals array`) };
    }
    return { amounts };
}

/** Code-point order, as Python's sorted(). */
const byCodePoint = (a, b) => {
    if (a === b) return 0;
    return a < b ? -1 : 1;
};

/** Refuse amounts finer than the currency allows, or negative; null when none is. */
function amountRefusal(amounts, units) {
    const tooPrecise = [...amounts].filter(([, a]) => !fits(a, units)).map(([t]) => t).sort(byCodePoint);
    if (tooPrecise.length) {
        return failed(`Amounts have more decimal places than the currency allows (${units}): ${tooPrecise.join(', ')}`);
    }
    const negative = [...amounts].filter(([, a]) => a.coef < 0n).map(([t]) => t).sort(byCodePoint);
    if (negative.length) {
        return failed(`Amounts cannot be negative: ${negative.join(', ')}`);
    }
    return null;
}

/** A wrong component is FAILED; an unchecked one UNVERIFIABLE. */
function verdictOf(findings) {
    const wrong = findings.filter(x => x.status === FAILED);
    if (wrong.length) return failed(wrong.map(x => x.error).join('; '));
    const unproven = findings.filter(x => x.status === UNVERIFIABLE);
    if (unproven.length) {
        return unverifiable('Monetary components require explicit semantic proof before verification: ' +
            unproven.map(x => x.error).join('; '));
    }
    return passed();
}

/** Itemised amounts must each be payable and add up to the claim. */
function checkAmounts(component, label, amounts, claimed, units) {
    for (const amount of amounts) {
        if (amount.coef < 0n) return [failed(`${label}: amount ${show(amount)} is negative`)];
        if (!fits(amount, units)) {
            return [failed(`${label}: amount ${show(amount)} has more decimal places than allowed (${units})`)];
        }
    }
    const total = sumOf(amounts);
    if (!eq(total, claimed)) {
        return [failed(`${label} add up to ${show(total)}, but ${component} is ${show(claimed)}`)];
    }
    return [];
}

/**
 * Amounts from a list of { amount } objects, or from one such object.
 * { amounts: null, problem: null } when the value is not itemised at all.
 */
function readItems(value, label) {
    let list = value;
    if (isObject(list)) {
        if (!Object.prototype.hasOwnProperty.call(list, 'amount')) return { amounts: null, problem: null };
        list = [list];
    }
    if (!Array.isArray(list)) {
        return { amounts: null, problem: unverifiable(`${label} must be a list of objects with an amount`) };
    }
    const amounts = [];
    for (let i = 0; i < list.length; i++) {
        const amount = isObject(list[i]) ? parseAmount(own(list[i], 'amount')) : null;
        if (amount === null) return { amounts: null, problem: unverifiable(`${label}[${i}] has no valid amount`) };
        amounts.push(amount);
    }
    return { amounts, problem: null };
}

/** Fee and fulfillment: the itemised amounts must add up to the claim. */
function checkItemised(checkout, component, field, claimed, units) {
    let read = { amounts: null, problem: null };
    if (given(checkout, field)) read = readItems(checkout[field], field);
    if (read.problem) return [read.problem];
    if (read.amounts) return checkAmounts(component, field, read.amounts, claimed, units);
    if (claimed.coef !== 0n) {
        return [unverifiable(`${component} ${show(claimed)} has no itemised '${field}' amounts`)];
    }
    return [];
}

function checkDiscount(checkout, subtotal, discount, units, context) {
    if (cmp(discount, subtotal) > 0) {
        return [failed(`discount ${show(discount)} exceeds subtotal ${show(subtotal)}`)];
    }
    const byRate = checkDiscountRate(checkout, subtotal, discount, units, context);
    const byItems = checkDiscountsApplied(checkout, discount, units);
    const findings = [...byRate.findings, ...byItems.findings];
    if (!byRate.checked && !byItems.checked && !findings.length && discount.coef !== 0n) {
        findings.push(unverifiable(`discount ${show(discount)} has no discount_rate or discounts.applied amounts`));
    }
    return findings;
}

/** { checked: whether a discount_rate was given, findings }: discount = rate x subtotal. */
function checkDiscountRate(checkout, subtotal, discount, units, context) {
    if (!given(checkout, 'discount_rate')) return { checked: false, findings: [] };
    const rate = parseRate(checkout.discount_rate);
    if (rate === null) {
        return { checked: true, findings: [unverifiable(`discount_rate ${describe(checkout.discount_rate)} is not a rate from 0 to 1`)] };
    }
    const expected = roundTo(mul(subtotal, rate), units, context.roundingMode);
    if (!eq(expected, discount)) {
        return { checked: true, findings: [failed(`discount at rate ${show(rate)} of ${show(subtotal)} is ${show(expected)}, not ${show(discount)}`)] };
    }
    return { checked: true, findings: [] };
}

/** { checked: whether discounts.applied was checked, findings }: its amounts add up to the discount. */
function checkDiscountsApplied(checkout, discount, units) {
    const discounts = own(checkout, 'discounts');
    if (!given(discounts, 'applied')) return { checked: false, findings: [] };
    const { amounts, problem } = readItems(discounts.applied, 'discounts.applied');
    if (problem) return { checked: false, findings: [problem] };
    if (!amounts) {
        return { checked: false, findings: [unverifiable('discounts.applied must be a list of objects with an amount')] };
    }
    return { checked: true, findings: checkAmounts('discount', 'discounts.applied', amounts, discount, units) };
}

/** The amount tax is charged on, from the base the checkout names (exact names only). */
function taxBase(checkout, subtotal, discount, fulfillment, fee) {
    let name;
    if (given(checkout, 'tax_basis')) {
        name = checkout.tax_basis;
        if (typeof name !== 'string' || !TAX_BASES.includes(name)) {
            return { problem: unverifiable(`tax_basis ${describe(name)} is not one of ${TAX_BASES.join(', ')}`) };
        }
    } else if (discount.coef === 0n && fulfillment.coef === 0n && fee.coef === 0n) {
        name = 'subtotal';
    } else {
        return { problem: unverifiable('tax_basis is required when the checkout has a discount, fulfillment or fee') };
    }
    if (name === 'subtotal') return { base: subtotal };
    if (name === 'subtotal_after_discount') return { base: sub(subtotal, discount) };
    return { base: add(sub(subtotal, discount), fulfillment) };
}

/** components: { subtotal, discount, fulfillment, fee, tax }, as read from totals. */
function checkTax(checkout, components, units, context) {
    const { subtotal, discount, fulfillment, fee, tax } = components;
    const sources = ['tax_rate', 'tax_lines', 'tax_breakdown'].filter(key => given(checkout, key));
    if (!sources.length) {
        return tax.coef !== 0n ? [unverifiable(`tax ${show(tax)} has no tax_rate or tax_lines to check it against`)] : [];
    }
    const { base, problem } = taxBase(checkout, subtotal, discount, fulfillment, fee);
    if (problem) return [problem];

    const findings = [];
    if (sources.includes('tax_rate')) {
        const rate = parseRate(checkout.tax_rate);
        if (rate === null) {
            findings.push(unverifiable(`tax_rate ${describe(checkout.tax_rate)} is not a rate from 0 to 1`));
        } else {
            const expected = roundTo(mul(base, rate), units, context.roundingMode);
            if (!eq(expected, tax)) {
                findings.push(failed(`tax at rate ${show(rate)} of ${show(base)} is ${show(expected)}, not ${show(tax)}`));
            }
        }
    }
    for (const key of ['tax_lines', 'tax_breakdown']) {
        if (sources.includes(key)) findings.push(...checkTaxLines(key, checkout[key], base, tax, units, context));
    }
    return findings;
}

/** Each line is rate x base; the lines add up to the tax. */
function checkTaxLines(key, lines, base, tax, units, context) {
    if (!Array.isArray(lines)) return [unverifiable(`${key} must be a list of objects with a rate and an amount`)];
    const amounts = [];
    const findings = [];
    for (let i = 0; i < lines.length; i++) {
        const line = lines[i];
        if (!isObject(line)) return [unverifiable(`${key}[${i}] is not an object with a rate and an amount`)];
        const rate = parseRate(own(line, 'rate'));
        const amount = parseAmount(own(line, 'amount'));
        if (rate === null || amount === null) {
            return [unverifiable(`${key}[${i}] needs a rate from 0 to 1 and a valid amount`)];
        }
        const expected = roundTo(mul(base, rate), units, context.roundingMode);
        if (!eq(expected, amount)) {
            findings.push(failed(`${key}[${i}] at rate ${show(rate)} of ${show(base)} is ${show(expected)}, not ${show(amount)}`));
        }
        amounts.push(amount);
    }
    return findings.concat(checkAmounts('tax', key, amounts, tax, units));
}

// State Guard - Verify checkout state. In the minor format (the default) the
// status is one of UCP_STATUSES, required and compared exactly, as the Python
// StateGuard; in the decimal format, the statuses before 0.7.0.
function verifyState(checkout, options) {
    const context = makeContext(options);
    if (!isObject(checkout)) return failed('Checkout must be a JSON object');
    return context.minor ? verifyStateMinor(checkout) : verifyStateDecimal(checkout);
}

// The Python StateGuard's decimal rules, as Python reads them: a status that
// is not text (null, a number, a list) is FAILED, an order is missing only
// when absent or null, and line_items are missing when Python reads them as
// empty.
function verifyStateDecimal(checkout) {
    const given = own(checkout, 'status');
    const raw = given === undefined ? '' : given;
    if (!isText(raw)) return failed(`Invalid status ${describe(raw)}: not text`);
    const status = raw.toLowerCase();

    if (status && !DECIMAL_STATUSES.includes(status)) {
        return failed(`Invalid status ${describe(status)}`);
    }

    // completed -> order must exist
    const order = own(checkout, 'order');
    if (status === 'completed' && (order === undefined || order === null)) {
        return failed("Status is 'completed' but order is missing");
    }

    // non-incomplete -> line_items should exist
    if (status && status !== 'incomplete' && isEmpty(own(checkout, 'line_items'))) {
        return failed(`Status is '${status}' but line_items is empty`);
    }

    return passed();
}

/** True for what Python reads as an empty value (None, [], {}, "", 0, False). */
function isEmpty(value) {
    if (value === undefined || value === null || value === false || value === 0 || value === '') return true;
    if (Array.isArray(value)) return value.length === 0;
    return isObject(value) && Object.keys(value).length === 0;
}

// Line Items Guard - the Python LineItemsGuard, rule for rule: each line is
// price x quantity rounded half up to the currency's minor units, and the
// lines add up to the subtotal exactly. A line with no price is UNVERIFIABLE.
// That is the decimal format; the minor format is verifyLineItemsMinor.
function verifyLineItems(checkout, options) {
    const context = makeContext(options);
    if (!isObject(checkout)) return failed('Checkout must be a JSON object');
    const version = versionFinding(checkout, context);
    if (version) return version;
    return context.minor ? verifyLineItemsMinor(checkout, context) : verifyLineItemsDecimal(checkout, context);
}

function verifyLineItemsDecimal(checkout, context) {
    const lineItems = checkout.line_items;
    if (isEmpty(lineItems)) return passed();
    if (!Array.isArray(lineItems)) return failed('line_items must be a list');

    const units = unitsOf(checkout);
    if (units === null) return unverifiable(`Unknown currency code: ${describe(checkout.currency)}`);

    const errors = [];
    const unproven = [];
    let calculated = ZERO;
    lineItems.forEach((item, i) => {
        const line = checkLine(item, i, units, context);
        errors.push(...line.errors);
        if (line.unproven) unproven.push(line.unproven);
        if (line.total) calculated = add(calculated, line.total);
    });
    errors.push(...subtotalErrors(checkout, unproven.length ? null : calculated, units));

    if (errors.length) return failed(errors.join('; '));
    if (unproven.length) return unverifiable(unproven.join('; '));
    return passed();
}

const absent = value => value === undefined || value === null;

/** One line: { total, errors, unproven }; total is price x quantity rounded half up, or null. */
function checkLine(item, i, units, context) {
    const refuse = error => ({ total: null, errors: [error], unproven: null });
    if (!isObject(item)) return refuse(`Item ${i}: not an object`);
    const id = describe(item.id === undefined ? `item-${i}` : item.id);
    let price = item.price;
    if (absent(price) && isObject(item.item)) price = item.item.price;

    let quantity = item.quantity;
    if (absent(quantity)) {
        quantity = 1;
    } else if (typeof quantity !== 'number' || !Number.isSafeInteger(quantity) || quantity < 1) {
        return refuse(`Item ${id}: quantity must be positive integer, got ${describe(quantity)}`);
    }

    if (absent(price)) return { total: null, errors: [], unproven: `Item ${id}: no price, so the subtotal cannot be checked` };
    const unitPrice = parseAmount(price);
    if (unitPrice === null) return refuse(`Item ${id}: invalid price format (${describe(price)})`);
    if (unitPrice.coef < 0n) return refuse(`Item ${id}: price cannot be negative (${show(unitPrice)})`);

    const exact = mul(unitPrice, { coef: BigInt(quantity), exp: 0 });
    const total = roundTo(exact, units, context.roundingMode);
    const stated = absent(item.total) ? item.line_total : item.total;
    if (absent(stated)) return { total, errors: [], unproven: null };
    const statedAmount = parseAmount(stated);
    if (statedAmount === null) {
        return { total, errors: [`Item ${id}: invalid line_total format (${describe(stated)})`], unproven: null };
    }
    if (!eq(statedAmount, total) && !eq(statedAmount, exact)) {
        return {
            total,
            errors: [`Item ${id}: ${show(unitPrice)} x ${quantity} = ${show(total)}, but line_total shows ${show(statedAmount)}`],
            unproven: null,
        };
    }
    return { total, errors: [], unproven: null };
}

/**
 * The subtotal must be given once and equal the lines exactly. The type is
 * compared without case, as the Money Guard reads it. With calculated null
 * (a line has no price) only a repeated subtotal is refused.
 */
function subtotalErrors(checkout, calculated, units) {
    const totals = Array.isArray(checkout.totals) ? checkout.totals : [];
    const subtotals = totals.filter(t => isObject(t) && typeof t.type === 'string' && t.type.toLowerCase() === 'subtotal');
    if (subtotals.length > 1) return ['Subtotal appears more than once in totals'];
    if (subtotals.length === 0 || calculated === null) return [];
    const declared = parseAmount(subtotals[0].amount);
    if (declared === null) return [`Subtotal is not a finite number: ${describe(subtotals[0].amount)}`];
    if (!fits(declared, units)) {
        return [`Subtotal ${show(declared)} has more decimal places than the currency allows (${units})`];
    }
    if (!eq(calculated, declared)) {
        return [`Subtotal mismatch: line items sum to ${show(calculated)}, but subtotal is ${show(declared)}`];
    }
    return [];
}

// ---------------------------------------------------------------------------
// The minor format: checkouts as UCP 2026-08-25 defines them, rule for rule as
// src/qwed_ucp/guards/_ucp.py. Every amount is a signed integer in minor units
// within +-(2^53 - 1), worked with as a BigInt. Nothing is repaired: a wrong
// sign, a fraction, text or an out-of-range number is FAILED, and a type is
// compared exactly as written.
// ---------------------------------------------------------------------------

const NEGATIVE_TYPES = new Set(['discount', 'items_discount']);
const NON_NEGATIVE_TYPES = new Set(['subtotal', 'fulfillment', 'tax', 'fee']);
const WELL_KNOWN_TYPES = new Set([...NEGATIVE_TYPES, ...NON_NEGATIVE_TYPES, 'total']);
const VERSION_TEXT = /^\d{4}-\d{2}-\d{2}$/; // \d is ASCII 0-9 here (no u flag)
const MAX_SCALE = 15;
const MAX_SAFE = BigInt(Number.MAX_SAFE_INTEGER);

/** A UCP amount: an integer within +-(2^53 - 1) as a BigInt, or null. */
function toMinor(value) {
    if (typeof value !== 'number' || !Number.isInteger(value)) return null;
    const n = BigInt(value);
    return n >= -MAX_SAFE && n <= MAX_SAFE ? n : null;
}

const amountError = (label, value) => `${label}: amount ${describe(value)} is not an integer within +-${Number.MAX_SAFE_INTEGER}`;
const finding = (status, component, error) => ({ verified: false, status, component, error });
const failedOn = (component, error) => finding(FAILED, component, error);
const unprovenOn = (component, error) => finding(UNVERIFIABLE, component, error);
const isText = value => typeof value === 'string';

/** Round an exact { coef, exp } to a whole minor unit with the context's mode. */
function roundWhole(a, context) {
    if (a.exp >= 0) return a.coef * 10n ** BigInt(a.exp);
    return roundTo(a, 0, context.roundingMode).coef;
}

const times = (amount, rate) => mul({ coef: amount, exp: 0 }, rate);

/**
 * Whether the payload's ucp.version can be read in this context: null, or the
 * refusal. As the Python version_finding.
 */
function versionFinding(checkout, context) {
    const ucp = own(checkout, 'ucp');
    if (!context.minor) {
        if (isObject(ucp) && !absent(own(ucp, 'version'))) {
            return unverifiable(`payload declares UCP version ${describe(ucp.version)}; amounts in the decimal ` +
                "format follow no UCP version (use amountFormat: 'minor')");
        }
        return null;
    }
    // The minor format needs the configured version: an absent ucp or
    // ucp.version (null counts as absent) leaves nothing to read the amounts
    // against, as an unsupported or a different version does.
    if (!absent(ucp) && !isObject(ucp)) return failed('ucp must be an object');
    const version = absent(ucp) ? undefined : own(ucp, 'version');
    if (absent(version)) {
        return unverifiable(`payload declares no ucp.version; this verifier reads UCP ${context.specVersion}`);
    }
    if (!isText(version) || !VERSION_TEXT.test(version)) {
        return failed(`ucp.version ${describe(version)} is not a YYYY-MM-DD version`);
    }
    if (!SPEC_VERSIONS.includes(version)) {
        return unverifiable(`UCP version ${version} is not supported (supported: ${SPEC_VERSIONS.join(', ')})`);
    }
    if (version !== context.specVersion) {
        return unverifiable(`payload declares UCP version ${version}, but this verifier reads ${context.specVersion}`);
    }
    return null;
}

function signError(label, type, amount) {
    if (NEGATIVE_TYPES.has(type) && amount >= 0n) return `${label}: ${type} must be negative, got ${amount}`;
    if (NON_NEGATIVE_TYPES.has(type) && amount < 0n) return `${label}: ${type} cannot be negative, got ${amount}`;
    if (type === 'total' && amount < 0n) return `${label}: total cannot be negative, got ${amount}`;
    return null;
}

/** An entry's sub-lines must be { display_text, amount } adding up to it. */
function linesError(label, entry, amount) {
    const lines = own(entry, 'lines');
    if (absent(lines)) return null;
    if (!Array.isArray(lines)) return `${label}.lines must be a list`;
    let sum = 0n;
    for (let i = 0; i < lines.length; i++) {
        if (!isObject(lines[i]) || !isText(own(lines[i], 'display_text'))) {
            return `${label}.lines[${i}] must be an object with a text display_text`;
        }
        const lineAmount = toMinor(own(lines[i], 'amount'));
        if (lineAmount === null) return amountError(`${label}.lines[${i}]`, own(lines[i], 'amount'));
        sum += lineAmount;
    }
    return sum === amount ? null : `${label}.lines add up to ${sum}, but the entry is ${amount}`;
}

/** An entry's sign, display_text and sub-lines: why it is refused, or null (as the Python _entry_problem). */
function entryProblem(where, entry, type, amount) {
    const problem = signError(where, type, amount);
    if (problem) return problem;
    const displayText = own(entry, 'display_text');
    if (!absent(displayText) && !isText(displayText)) return `${where}: display_text must be text`;
    if (!WELL_KNOWN_TYPES.has(type) && absent(displayText)) return `${where}: a business-defined type needs display_text`;
    return linesError(where, entry, amount);
}

/** One entry of a totals array: { entry } or { problem }, as the Python _read_entry. */
function readEntry(entry, where) {
    if (!isObject(entry) || !isText(own(entry, 'type'))) return { problem: `${where} must be an object with a text type` };
    const type = entry.type;
    const label = `${where} (${describe(type)})`;
    const amount = toMinor(own(entry, 'amount'));
    if (amount === null) return { problem: amountError(label, own(entry, 'amount')) };
    const problem = entryProblem(label, entry, type, amount);
    return problem ? { problem } : { entry: { type, amount } };
}

/** Read a totals array: { entries } or { problem }, as the Python read_entries. */
function readEntries(entries, label, checkoutLevel) {
    if (!Array.isArray(entries) || (checkoutLevel && entries.length === 0)) {
        return { problem: `${label} must be a ${checkoutLevel ? 'non-empty ' : ''}list` };
    }
    const read = [];
    for (let i = 0; i < entries.length; i++) {
        const { entry, problem } = readEntry(entries[i], `${label}[${i}]`);
        if (problem) return { problem };
        read.push(entry);
    }
    return { entries: read };
}

const countOf = (entries, type) => entries.filter(e => e.type === type).length;
const sumOfType = (entries, type) => entries.filter(e => e.type === type).reduce((a, e) => a + e.amount, 0n);

/** Amounts from a list of { amount } objects, or one such object: { amounts, problem, given }. */
function itemisedMinor(value, label) {
    let list = value;
    if (isObject(list)) {
        if (!Object.prototype.hasOwnProperty.call(list, 'amount')) return { amounts: null, problem: null, given: false };
        list = [list];
    }
    if (!Array.isArray(list)) return { amounts: null, problem: `${label} must be a list of objects with an amount`, given: true };
    const amounts = [];
    for (let i = 0; i < list.length; i++) {
        const raw = isObject(list[i]) ? own(list[i], 'amount') : undefined;
        const amount = toMinor(raw);
        if (amount === null) return { amounts: null, problem: amountError(`${label}[${i}]`, raw), given: true };
        if (amount < 0n) return { amounts: null, problem: `${label}[${i}]: amount ${amount} is negative`, given: true };
        amounts.push(amount);
    }
    return { amounts, problem: null, given: true };
}

/** Fulfillment and fee: the integrator's itemised amounts add up to the claim. */
function checkItemisedMinor(checkout, component, field, claimed) {
    let isGiven = false;
    if (given(checkout, field)) {
        const read = itemisedMinor(checkout[field], field);
        if (read.problem) return [failedOn(component, read.problem)];
        isGiven = read.given;
        if (isGiven) {
            const sum = read.amounts.reduce((a, b) => a + b, 0n);
            if (sum !== claimed) return [failedOn(component, `${field} add up to ${sum}, but ${component} is ${claimed}`)];
        }
    }
    if (!isGiven && claimed !== 0n) {
        return [unprovenOn(component, `${component} ${claimed} has no itemised '${field}' amounts`)];
    }
    return [];
}

// The first segment of an RFC 9535 JSONPath query, as the Python
// _DOT_SEGMENT and _BRACKET_SEGMENT: a member name in dot notation, or one
// quoted name in brackets. \w is ASCII [A-Za-z0-9_] here (no u flag).
const DOT_SEGMENT = /^\$\.([A-Za-z_]\w*)/;
const BRACKET_SEGMENT = /^\$\[[ \t\n\r]*('[^'\\]*'|"[^"\\]*")[ \t\n\r]*\]/;
// After line_items, as the Python _ALL_LINES and _ONE_LINE: every line, or
// one line by its RFC 9535 index, then a path inside that line.
const ALL_LINES = /^(?:\[[ \t\n\r]*\*[ \t\n\r]*\]|\.\*)(?=[.[]|$)/;
const ONE_LINE = /^\[[ \t\n\r]*(0|[1-9]\d*)[ \t\n\r]*\](?=[.[]|$)/;
// Inside a line, one step at a time, as the Python _IN_LINE_STEPS: a member
// name (dot or quoted), an index or a wildcard.
const IN_LINE_STEPS = [
    /\.(?:[A-Za-z_]\w*|\*)/y,
    /\[[ \t\n\r]*(?:'[^'\\]*'|"[^"\\]*")[ \t\n\r]*\]/y,
    /\[[ \t\n\r]*(?:\*|0|[1-9]\d*)[ \t\n\r]*\]/y,
];

/** True if path.slice(pos) is only steps of IN_LINE_STEPS (as the Python _in_line). */
function inLine(path, pos) {
    while (pos < path.length) {
        let next = -1;
        for (const step of IN_LINE_STEPS) {
            step.lastIndex = pos;
            if (step.test(path)) {
                next = step.lastIndex;
                break;
            }
        }
        if (next < 0) return false;
        pos = next;
    }
    return true;
}

/** allocationTarget for a path on line_items, from what follows it (as the Python _line_items_target). */
function lineItemsTarget(rest, lineCount) {
    if (rest === '') return lineCount > 0 ? 'lines' : 'none';
    const all = ALL_LINES.exec(rest);
    const index = all ? null : ONE_LINE.exec(rest);
    const lines = all || index;
    if (!lines || !inLine(rest, lines[0].length)) return 'unknown';
    // Compared by length first, as the Python: an index longer than the
    // line count is past the last line, and is never converted.
    const selected = all
        ? lineCount > 0
        : index[1].length <= String(lineCount).length && BigInt(index[1]) < BigInt(lineCount);
    // A path into a line is not resolved against it (as the Python): when
    // the line exists, whether the path selects anything is not known.
    if (selected && lines[0].length < rest.length) return 'unknown';
    return selected ? 'lines' : 'none';
}

/**
 * Where an allocation path points: 'lines', 'none', 'other', 'unknown' or
 * 'invalid' (as the Python allocation_target). 'none' is a line_items path
 * that selects no line.
 */
function allocationTarget(path, lineCount) {
    if (!path.startsWith('$')) return 'invalid';
    if (path === '$') return 'other';
    const dot = DOT_SEGMENT.exec(path);
    const match = dot || BRACKET_SEGMENT.exec(path);
    if (!match) return 'unknown';
    const rest = path.slice(match[0].length);
    if (rest !== '' && rest[0] !== '.' && rest[0] !== '[') return 'unknown';
    const name = dot ? match[1] : match[1].slice(1, -1);
    if (name !== 'line_items') return 'other';
    return lineItemsTarget(rest, lineCount);
}

/**
 * One allocation: { share, target } or { problem }, as the Python
 * _read_allocation. The target is 'lines', 'other' or 'unknown'.
 */
function readAllocation(where, allocation, lineCount) {
    const path = isObject(allocation) ? own(allocation, 'path') : undefined;
    const share = isObject(allocation) ? toMinor(own(allocation, 'amount')) : null;
    if (!isText(path) || share === null || share < 0n) {
        return { problem: failedOn('discount', `${where} needs a text path and an amount of 0 or more`) };
    }
    const target = allocationTarget(path, lineCount);
    if (target === 'invalid') return { problem: failedOn('discount', `${where}: path ${describe(path)} is not a JSONPath query`) };
    if (target === 'none') return { problem: failedOn('discount', `${where}: path ${describe(path)} selects no line item`) };
    return { share, target };
}

/**
 * The side an entry's allocations put it on, as the Python _allocations_side:
 * { side: 'items' | 'discount' | 'unplaced' } or { problem }.
 */
function allocationsSide(where, allocations, amount, lineCount) {
    if (!Array.isArray(allocations)) return { problem: failedOn('discount', `${where}.allocations must be a list`) };
    let allocated = 0n;
    const targets = new Set();
    for (let j = 0; j < allocations.length; j++) {
        const { share, target, problem } = readAllocation(`${where}.allocations[${j}]`, allocations[j], lineCount);
        if (problem) return { problem };
        allocated += share;
        targets.add(target);
    }
    if (allocated !== amount) return { problem: failedOn('discount', `${where}: allocations add up to ${allocated}, not ${amount}`) };
    if (targets.has('unknown') || (targets.has('lines') && targets.has('other'))) return { side: 'unplaced' };
    return { side: targets.has('lines') ? 'items' : 'discount' };
}

/** One discounts.applied entry: { amount, side } or { problem }, as the Python _read_applied_entry. */
function readAppliedEntry(where, entry, lineCount) {
    const raw = isObject(entry) ? own(entry, 'amount') : undefined;
    const amount = toMinor(raw);
    if (amount === null) return { problem: failedOn('discount', amountError(where, raw)) };
    if (amount <= 0n) return { problem: failedOn('discount', `${where}: amount must be positive (a magnitude), got ${amount}`) };
    const allocations = own(entry, 'allocations');
    if (absent(allocations)) return { amount, side: 'discount' };
    const { side, problem } = allocationsSide(where, allocations, amount, lineCount);
    return problem ? { problem } : { amount, side };
}

/** discounts.applied: positive magnitudes, split between discount and items_discount by their allocations. */
function readApplied(applied, lineCount) {
    if (!Array.isArray(applied)) return { problems: [failedOn('discount', 'discounts.applied must be a list')] };
    const sides = { discount: 0n, items: 0n, unplaced: 0n };
    for (let i = 0; i < applied.length; i++) {
        const { amount, side, problem } = readAppliedEntry(`discounts.applied[${i}]`, applied[i], lineCount);
        if (problem) return { problems: [problem] };
        sides[side] += amount;
    }
    const total = sides.discount + sides.items + sides.unplaced;
    return { applied: { discountSide: sides.discount, itemsSide: sides.items, total, split: sides.unplaced === 0n }, problems: [] };
}

/**
 * One line's items_discount entries as a magnitude, as the Python
 * _line_items_discount: { magnitude } (null when the line has no totals list)
 * or { problem }.
 */
function lineItemsDiscount(index, line) {
    const totals = isObject(line) ? own(line, 'totals') : undefined;
    if (!Array.isArray(totals)) return { magnitude: null };
    let magnitude = 0n;
    for (let j = 0; j < totals.length; j++) {
        const entry = totals[j];
        if (!(isObject(entry) && own(entry, 'type') === 'items_discount')) continue;
        const amount = toMinor(own(entry, 'amount'));
        if (amount === null || amount >= 0n) {
            return { problem: failedOn('items_discount', `line_items[${index}].totals[${j}]: items_discount must be a negative integer`) };
        }
        magnitude -= amount;
    }
    return { magnitude };
}

/**
 * The line items' own items_discount entries, as the Python _line_rollup:
 * { rollup: { known, complete } (or null when there are no lines), problems }.
 * A line without totals makes the sum incomplete; one with totals but no
 * items_discount adds 0.
 */
function lineRollup(checkout) {
    const lines = own(checkout, 'line_items');
    if (!Array.isArray(lines) || lines.length === 0) return { rollup: null, problems: [] };
    let known = 0n;
    let complete = true;
    for (let i = 0; i < lines.length; i++) {
        const { magnitude, problem } = lineItemsDiscount(i, lines[i]);
        if (problem) return { rollup: null, problems: [problem] };
        if (magnitude === null) complete = false;
        else known += magnitude;
    }
    return { rollup: { known, complete }, problems: [] };
}

/** discount against discount_rate: { findings, proven }, as the Python _check_discount_rate. */
function checkDiscountRateMinor(checkout, subtotal, discount, context) {
    if (!given(checkout, 'discount_rate')) return { findings: [], proven: false };
    const rate = parseRate(checkout.discount_rate);
    if (rate === null) {
        return { findings: [unprovenOn('discount', `discount_rate ${describe(checkout.discount_rate)} is not a rate from 0 to 1`)], proven: false };
    }
    const expected = roundWhole(times(subtotal, rate), context);
    if (expected !== discount) {
        return { findings: [failedOn('discount', `discount at rate ${show(rate)} of ${subtotal} is ${expected}, not ${discount}`)], proven: true };
    }
    return { findings: [], proven: true };
}

/** Both discounts against discounts.applied: { findings, proven }, as the Python _check_applied. */
function checkAppliedMinor(checkout, discount, items) {
    const discounts = own(checkout, 'discounts');
    if (!given(discounts, 'applied')) return { findings: [], proven: false };
    const lines = own(checkout, 'line_items');
    const { applied, problems } = readApplied(discounts.applied, Array.isArray(lines) ? lines.length : 0);
    if (!applied) return { findings: problems, proven: false };
    if (applied.total !== discount + items) {
        return { findings: [failedOn('discount', `discounts.applied add up to ${applied.total}, but the discounts are ${discount + items}`)], proven: false };
    }
    if (!applied.split) {
        return {
            findings: [unprovenOn('discount', 'discounts.applied has an entry allocated both to line items and elsewhere, ' +
                'or to a path whose target cannot be placed')],
            proven: false,
        };
    }
    const findings = [];
    if (applied.discountSide !== discount) {
        findings.push(failedOn('discount', `discounts.applied (not on line items) add up to ${applied.discountSide}, but discount is ${discount}`));
    }
    if (applied.itemsSide !== items) {
        findings.push(failedOn('items_discount', `discounts.applied on line items add up to ${applied.itemsSide}, but items_discount is ${items}`));
    }
    return { findings, proven: true };
}

/** items_discount against the lines' own entries: { findings, proven }, as the Python _check_line_rollup. */
function checkLineRollupMinor(checkout, items) {
    const { rollup, problems } = lineRollup(checkout);
    if (rollup === null) return { findings: problems, proven: false };
    if (rollup.complete && rollup.known !== items) {
        return { findings: [failedOn('items_discount', `the line items' items_discount add up to ${rollup.known}, but items_discount is ${items}`)], proven: true };
    }
    if (rollup.known > items) {
        return {
            findings: [failedOn('items_discount', `the line items' items_discount add up to at least ${rollup.known}, but items_discount is ${items}`)],
            proven: rollup.complete,
        };
    }
    return { findings: [], proven: rollup.complete };
}

/** discount and items_discount (as magnitudes) against their bases. */
function checkDiscountsMinor(checkout, subtotal, discount, items, context) {
    if (discount + items > subtotal) {
        return [failedOn('discount', `discounts ${discount + items} exceed the subtotal ${subtotal}`)];
    }
    const rate = checkDiscountRateMinor(checkout, subtotal, discount, context);
    const applied = checkAppliedMinor(checkout, discount, items);
    const rollup = checkLineRollupMinor(checkout, items);
    const findings = [...rate.findings, ...applied.findings, ...rollup.findings];
    if (discount !== 0n && !(rate.proven || applied.proven)) {
        findings.push(unprovenOn('discount', `discount ${discount} has no discount_rate or discounts.applied`));
    }
    if (items !== 0n && !(applied.proven || rollup.proven)) {
        findings.push(unprovenOn('items_discount', `items_discount ${items} has no line item discounts or discounts.applied`));
    }
    return findings;
}

function taxBaseMinor(checkout, subtotal, discounts, fulfillment, fee) {
    let name;
    if (given(checkout, 'tax_basis')) {
        name = checkout.tax_basis;
        if (!isText(name) || !TAX_BASES.includes(name)) {
            return { problem: unprovenOn('tax', `tax_basis ${describe(name)} is not one of ${TAX_BASES.join(', ')}`) };
        }
    } else if (discounts === 0n && fulfillment === 0n && fee === 0n) {
        name = 'subtotal';
    } else {
        return { problem: unprovenOn('tax', 'tax_basis is required when the checkout has a discount, fulfillment or fee') };
    }
    if (name === 'subtotal') return { base: subtotal };
    if (name === 'subtotal_after_discount') return { base: subtotal - discounts };
    return { base: subtotal - discounts + fulfillment };
}

function checkTaxMinor(checkout, subtotal, discounts, fulfillment, fee, tax, context) {
    const sources = ['tax_rate', 'tax_lines', 'tax_breakdown'].filter(key => given(checkout, key));
    if (!sources.length) {
        return tax !== 0n ? [unprovenOn('tax', `tax ${tax} has no tax_rate or tax_lines to check it against`)] : [];
    }
    // Without a basis the rates cannot be checked, but the tax lines' shapes,
    // signs and sum still are (as the Python check_tax).
    const { base, problem } = taxBaseMinor(checkout, subtotal, discounts, fulfillment, fee);
    const findings = problem ? [problem] : [];
    if (sources.includes('tax_rate') && !problem) {
        const rate = parseRate(checkout.tax_rate);
        if (rate === null) {
            findings.push(unprovenOn('tax', `tax_rate ${describe(checkout.tax_rate)} is not a rate from 0 to 1`));
        } else {
            const expected = roundWhole(times(base, rate), context);
            if (expected !== tax) findings.push(failedOn('tax', `tax at rate ${show(rate)} of ${base} is ${expected}, not ${tax}`));
        }
    }
    for (const key of ['tax_lines', 'tax_breakdown']) {
        if (sources.includes(key)) findings.push(...checkTaxLinesMinor(key, checkout[key], base, tax, context));
    }
    return findings;
}

function checkTaxLinesMinor(key, lines, base, tax, context) {
    if (!Array.isArray(lines)) return [failedOn('tax', `${key} must be a list of objects with a rate and an amount`)];
    // Every line is checked, as the Python _check_tax_lines.
    const findings = [];
    let sum = 0n;
    let summable = true;
    for (let i = 0; i < lines.length; i++) {
        const line = lines[i];
        if (!isObject(line)) {
            findings.push(failedOn('tax', `${key}[${i}] is not an object with a rate and an amount`));
            summable = false;
            continue;
        }
        const amount = toMinor(own(line, 'amount'));
        if (amount === null || amount < 0n) {
            findings.push(failedOn('tax', `${key}[${i}]: amount ${describe(own(line, 'amount'))} is not an integer of 0 or more`));
            summable = false;
            continue;
        }
        sum += amount;
        if (base === undefined) continue;
        const rate = parseRate(own(line, 'rate'));
        if (rate === null) {
            findings.push(unprovenOn('tax', `${key}[${i}] rate ${describe(own(line, 'rate'))} is not a rate from 0 to 1`));
            continue;
        }
        const expected = roundWhole(times(base, rate), context);
        if (expected !== amount) findings.push(failedOn('tax', `${key}[${i}] at rate ${show(rate)} of ${base} is ${expected}, not ${amount}`));
    }
    if (summable && sum !== tax) findings.push(failedOn('tax', `${key} add up to ${sum}, but tax is ${tax}`));
    return findings;
}

// Money Guard, minor format: the specification's own rules (sign table,
// exactly one subtotal and one total, sub-lines, every entry but total adds up
// to total), then each discount and charge against its basis. As the Python
// MoneyGuard: a wrong total or component is FAILED, one with no basis
// UNVERIFIABLE.
function verifyTotalsMinor(checkout, context) {
    const { entries, problem } = readEntries(own(checkout, 'totals'), 'totals', true);
    if (problem) return failed(problem);
    for (const required of ['subtotal', 'total']) {
        const count = countOf(entries, required);
        if (count !== 1) return failed(`totals must have exactly one ${required}, found ${count}`);
    }
    const currency = own(checkout, 'currency');
    if (absent(currency) || minorUnitsFor(currency) === null) {
        return unverifiable(`Unknown currency code: ${describe(currency)}`);
    }

    const subtotal = sumOfType(entries, 'subtotal');
    const discount = -sumOfType(entries, 'discount');
    const items = -sumOfType(entries, 'items_discount');
    const fulfillment = sumOfType(entries, 'fulfillment');
    const tax = sumOfType(entries, 'tax');
    const fee = sumOfType(entries, 'fee');
    const claimed = sumOfType(entries, 'total');
    const expected = entries.filter(e => e.type !== 'total').reduce((a, e) => a + e.amount, 0n);
    const business = entries.filter(e => !WELL_KNOWN_TYPES.has(e.type));

    const findings = [
        ...checkDiscountsMinor(checkout, subtotal, discount, items, context),
        ...checkItemisedMinor(checkout, 'fulfillment', 'shipping', fulfillment),
        ...checkItemisedMinor(checkout, 'fee', 'fees', fee),
        ...checkTaxMinor(checkout, subtotal, discount + items, fulfillment, fee, tax, context),
        ...business.map(e => unprovenOn(e.type, `${describe(e.type)} ${e.amount} is a business-defined type with no basis to check`)),
    ];
    if (expected !== claimed) {
        const difference = expected > claimed ? expected - claimed : claimed - expected;
        return failed(`Total mismatch: expected ${expected}, got ${claimed} (diff: ${difference})`);
    }
    return verdictOf(findings);
}

// State Guard, minor format: the UCP status values, and what each needs.
const UCP_STATUSES = ['incomplete', 'requires_escalation', 'ready_for_complete', 'complete_in_progress', 'completed', 'canceled'];
const NEEDS_LINES = new Set(['ready_for_complete', 'complete_in_progress', 'completed']);

function verifyStateMinor(checkout) {
    const status = own(checkout, 'status');
    if (!isText(status) || !UCP_STATUSES.includes(status)) {
        return failed(`Invalid status ${describe(status)}. Valid: ${UCP_STATUSES.join(', ')}`);
    }
    const order = own(checkout, 'order');
    const continueUrl = own(checkout, 'continue_url');
    if (status === 'requires_escalation' && !(isText(continueUrl) && continueUrl !== '')) {
        return failed("Status is 'requires_escalation' but 'continue_url' is missing");
    }
    if (status === 'completed' && !isObject(order)) return failed("Status is 'completed' but 'order' object is missing");
    if (status === 'complete_in_progress' && Object.prototype.hasOwnProperty.call(checkout, 'order')) {
        return failed("Status is 'complete_in_progress' but an 'order' is present");
    }
    const lines = own(checkout, 'line_items');
    if (NEEDS_LINES.has(status) && !(Array.isArray(lines) && lines.length > 0)) {
        return failed(`Status is '${status}' but 'line_items' is empty`);
    }
    return passed();
}

/** A line's quantity_unit scale: { scale } or { error } or { unproven }. */
function scaleOf(item, where, context) {
    const unit = own(item, 'quantity_unit');
    if (absent(unit)) return { scale: 0 };
    if (context.specVersion === '2026-04-08') return { unproven: `${where}: quantity_unit is not part of UCP 2026-04-08` };
    if (!isObject(unit)) return { error: `${where}: quantity_unit must be an object` };
    if (!isText(own(unit, 'unit')) || !isText(own(unit, 'display_text'))) {
        return { error: `${where}: quantity_unit needs a text unit and display_text` };
    }
    const rawScale = own(unit, 'scale');
    const scale = absent(rawScale) ? 0n : toMinor(rawScale);
    if (scale === null || scale < 0n || scale > BigInt(MAX_SCALE)) {
        return { error: `${where}: quantity_unit.scale ${describe(rawScale)} is not an integer from 0 to ${MAX_SCALE}` };
    }
    if (unit.unit === 'C62' && scale !== 0n) return { error: `${where}: unit C62 (each) must have scale 0, got ${scale}` };
    return { scale: Number(scale) };
}

// The line totals qwed-ucp checks at line level, as the Python
// _LINE_CHECKED_TYPES: any other amount in a line's totals has no basis there.
const LINE_CHECKED_TYPES = new Set(['subtotal', 'items_discount', 'total']);

/**
 * A line's own totals, as the Python _line_totals: { errors, unproven }.
 * Shape, signs, sub-lines and sum always; with the line amount (not null),
 * the subtotal against it too.
 */
function lineTotals(line, where, amount) {
    const totals = own(line, 'totals');
    if (absent(totals)) return { errors: [], unproven: [] };
    const { entries, problem } = readEntries(totals, `${where}.totals`, false);
    if (problem) return { errors: [problem], unproven: [] };
    const errors = ['subtotal', 'total']
        .filter(single => countOf(entries, single) > 1)
        .map(single => `${where}.totals has more than one ${single}`);
    if (errors.length) return { errors, unproven: [] };
    const unproven = entries
        .filter(e => !LINE_CHECKED_TYPES.has(e.type))
        .map(e => `${where}.totals: ${describe(e.type)} ${e.amount} has no basis to check at line level`);
    if (amount !== null && countOf(entries, 'subtotal') && sumOfType(entries, 'subtotal') !== amount) {
        errors.push(`${where}: price x quantity is ${amount}, but the line subtotal is ${sumOfType(entries, 'subtotal')}`);
    }
    // The line's subtotal is its price x quantity, stated or not; without a
    // price, the stated subtotal (and the total is not checked without one).
    let subtotal = amount;
    if (subtotal === null && countOf(entries, 'subtotal')) subtotal = sumOfType(entries, 'subtotal');
    if (subtotal !== null && countOf(entries, 'total')) {
        const parts = entries.filter(e => e.type !== 'subtotal' && e.type !== 'total').reduce((a, e) => a + e.amount, subtotal);
        if (parts !== sumOfType(entries, 'total')) {
            errors.push(`${where}: line totals add up to ${parts}, but the line total is ${sumOfType(entries, 'total')}`);
        }
    }
    return { errors, unproven };
}

/** price x quantity x 10^-scale, rounded once: { amount } or { error } or { unpriced }, as the Python _price_line. */
function priceLine(line, where, context) {
    // The quantity and quantity_unit are checked first (as the Python), so a
    // line with no price still reports them.
    const item = own(line, 'item');
    const quantityRaw = own(line, 'quantity');
    const quantity = absent(quantityRaw) ? 1n : toMinor(quantityRaw);
    if (quantity === null || quantity < 1n) return { error: `${where}: quantity ${describe(quantityRaw)} is not an integer of 1 or more` };
    const { scale, error, unproven } = isObject(item) ? scaleOf(item, where, context) : { scale: 0 };
    if (error) return { error };
    const priceRaw = isObject(item) ? own(item, 'price') : undefined;
    if (absent(priceRaw)) return { unpriced: `${where}: no item.price, so the subtotal cannot be checked` };
    const price = toMinor(priceRaw);
    if (price === null || price < 0n) return { error: `${where}: item.price ${describe(priceRaw)} is not an integer of 0 or more` };
    if (unproven) return { unpriced: unproven };
    return { amount: roundWhole({ coef: price * quantity, exp: -scale }, context) };
}

/** One line: { amount (or null), errors, unpriced (or null), unproven }; its totals are checked even without a price. */
function checkLineMinor(index, line, context) {
    const where = `line_items[${index}]`;
    if (!isObject(line)) return { amount: null, errors: [`${where}: not an object`], unpriced: null, unproven: [] };
    const priced = priceLine(line, where, context);
    const amount = priced.amount === undefined ? null : priced.amount;
    const totals = lineTotals(line, where, amount);
    return {
        amount,
        errors: (priced.error ? [priced.error] : []).concat(totals.errors),
        unpriced: priced.unpriced || null,
        unproven: totals.unproven,
    };
}

// Line Items Guard, minor format: each line is item.price x quantity x
// 10^-scale rounded once with the context's mode, its own totals agree with
// it, and exactly one checkout subtotal equals the sum of the lines.
function verifyLineItemsMinor(checkout, context) {
    const lines = own(checkout, 'line_items');
    // UCP requires line_items: without them the subtotal has no basis.
    if (absent(lines)) return failed('line_items is required: the subtotal has no basis');
    if (!Array.isArray(lines)) return failed('line_items must be a list');
    const errors = [];
    const unpriced = [];
    const unproven = [];
    let calculated = 0n;
    lines.forEach((line, i) => {
        const read = checkLineMinor(i, line, context);
        errors.push(...read.errors);
        unproven.push(...read.unproven);
        if (read.unpriced) unpriced.push(read.unpriced);
        if (read.amount !== null) calculated += read.amount;
    });
    const totals = own(checkout, 'totals');
    const subtotals = Array.isArray(totals) ? totals.filter(t => isObject(t) && own(t, 'type') === 'subtotal') : [];
    if (subtotals.length !== 1) {
        errors.push(`totals must have exactly one subtotal, found ${subtotals.length}`);
    } else if (!unpriced.length) {
        const stated = toMinor(own(subtotals[0], 'amount'));
        if (stated === null) errors.push(amountError('subtotal', own(subtotals[0], 'amount')));
        else if (stated !== calculated) errors.push(`Subtotal mismatch: line items add up to ${calculated}, but subtotal is ${stated}`);
    }
    // Minor units need no currency to add up, so a contradiction is FAILED
    // whatever the currency; an unknown one leaves the rest unproven.
    if (errors.length) return failed(errors.join('; '));
    const currency = own(checkout, 'currency');
    if (absent(currency) || minorUnitsFor(currency) === null) {
        return unverifiable(`Unknown currency code: ${describe(currency)}`);
    }
    if (unpriced.length || unproven.length) return unverifiable(unpriced.concat(unproven).join('; '));
    return passed();
}

// Structure Guard - the Python SchemaGuard with its default schemas
// (src/qwed_ucp/guards/schema.py: UCP_CHECKOUT_SCHEMA in the minor format,
// CHECKOUT_SCHEMA in the decimal format), rule for rule, so both
// implementations reach the same verdict. Only keys the checkout has are
// read; a key that is present must hold a valid value ("status": null is not
// a string). "integer" is a number with no fraction (100.0 is one, as JSON
// Schema reads it); "number" is any number.
const DECIMAL_STATUSES = ['incomplete', 'ready_for_complete', 'completed', 'failed', 'cancelled'];
const DECIMAL_TOTAL_TYPES = ['subtotal', 'tax', 'fulfillment', 'discount', 'fee', 'total'];
const CURRENCY_CODE = /^[A-Z]{3}$/;

const hasKey = (obj, key) => Object.prototype.hasOwnProperty.call(obj, key);
const isNumber = value => typeof value === 'number';
// JSON Schema's "minimum" refuses only what is below it, as the Python
// jsonschema compares.
const notBelow = (value, low) => Number.isNaN(value) || value >= low;
const safeWhole = (value, low) => Number.isInteger(value) && value >= low && value <= Number.MAX_SAFE_INTEGER;

function verifyStructure(checkout, options) {
    const context = makeContext(options);
    const problem = context.minor ? minorStructureProblem(checkout) : decimalStructureProblem(checkout);
    return problem ? failed(`Schema validation failed: ${problem}`) : passed();
}

/** What both schemas say of the checkout, its currency and its status. */
function commonStructureProblem(checkout, required, statuses) {
    if (!isObject(checkout)) return 'the checkout must be a JSON object';
    for (const key of required) {
        if (!hasKey(checkout, key)) return `'${key}' is a required property`;
    }
    const currency = checkout.currency;
    if (typeof currency !== 'string' || !CURRENCY_CODE.test(currency)) {
        return `currency must be three capital letters, got ${describe(currency)}`;
    }
    if (hasKey(checkout, 'status') && !(typeof checkout.status === 'string' && statuses.includes(checkout.status))) {
        return `status must be one of ${statuses.join(', ')}, got ${describe(checkout.status)}`;
    }
    return null;
}

/** The array's own problem, or the first entry `problemOf` finds wrong. */
function arrayProblem(checkout, key, problemOf) {
    if (!hasKey(checkout, key)) return null;
    const entries = checkout[key];
    if (!Array.isArray(entries)) return `'${key}' must be an array`;
    for (let i = 0; i < entries.length; i++) {
        if (!isObject(entries[i])) return `${key}[${i}] must be an object`;
        const problem = problemOf(entries[i]);
        if (problem) return `${key}[${i}]${problem}`;
    }
    return null;
}

function minorStructureProblem(checkout) {
    return commonStructureProblem(checkout, ['currency', 'line_items'], UCP_STATUSES)
        || arrayProblem(checkout, 'totals', total => {
            if (!hasKey(total, 'type') || !hasKey(total, 'amount')) return ' needs a type and an amount';
            if (typeof total.type !== 'string') return '.type must be a string';
            if (!safeWhole(total.amount, -Number.MAX_SAFE_INTEGER)) {
                return `.amount must be an integer within \u00b1${Number.MAX_SAFE_INTEGER}`;
            }
            return null;
        })
        || arrayProblem(checkout, 'line_items', line => {
            if (hasKey(line, 'quantity') && !safeWhole(line.quantity, 1)) {
                return `.quantity must be an integer from 1 to ${Number.MAX_SAFE_INTEGER}`;
            }
            if (!hasKey(line, 'item')) return null;
            if (!isObject(line.item)) return '.item must be an object';
            if (hasKey(line.item, 'price') && !safeWhole(line.item.price, 0)) {
                return `.item.price must be an integer from 0 to ${Number.MAX_SAFE_INTEGER}`;
            }
            return null;
        });
}

function decimalStructureProblem(checkout) {
    return commonStructureProblem(checkout, ['currency'], DECIMAL_STATUSES)
        || arrayProblem(checkout, 'totals', total => {
            if (!hasKey(total, 'type') || !hasKey(total, 'amount')) return ' needs a type and an amount';
            if (typeof total.type !== 'string' || !DECIMAL_TOTAL_TYPES.includes(total.type)) {
                return `.type must be one of ${DECIMAL_TOTAL_TYPES.join(', ')}`;
            }
            if (!isNumber(total.amount) || !notBelow(total.amount, 0)) return '.amount must be a number of at least 0';
            return null;
        })
        || arrayProblem(checkout, 'line_items', line => {
            if (!hasKey(line, 'id')) return ' needs an id';
            if (typeof line.id !== 'string') return '.id must be a string';
            if (hasKey(line, 'quantity') && !(Number.isInteger(line.quantity) && line.quantity >= 1)) {
                return '.quantity must be an integer of at least 1';
            }
            if (hasKey(line, 'price') && !(isNumber(line.price) && notBelow(line.price, 0))) {
                return '.price must be a number of at least 0';
            }
            return null;
        })
        || orderProblem(checkout);
}

function orderProblem(checkout) {
    if (!hasKey(checkout, 'order') || checkout.order === null) return null;
    const order = checkout.order;
    if (!isObject(order)) return 'order must be an object or null';
    for (const key of ['id', 'status']) {
        if (hasKey(order, key) && typeof order[key] !== 'string') return `order.${key} must be a string`;
    }
    return null;
}

// Export for use in Express.js
module.exports = {
    createQWEDUCPMiddleware,
    shouldVerifyRequest,
    passedOnMessage,
    verifyCheckoutLocally,
    verifyCurrency,
    verifyTotalsMath,
    verifyState,
    verifyLineItems,
    verifyStructure,
    makeContext,
    toVerificationContext,
};
