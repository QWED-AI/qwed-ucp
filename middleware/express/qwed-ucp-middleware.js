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

    return async function qwedUCPMiddleware(req, res, next) {
        if (!shouldVerifyRequest(req, methods, pathForms)) {
            return next();
        }

        if (rejectUnparseableBody(req, res)) return;

        try {
            const result = verifyCheckoutLocally(req.body);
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
                code: 'INTERNAL_VERIFICATION_ERROR'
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

function rejectUnparseableBody(req, res) {
    if (req.is('application/json') && req.body && typeof req.body === 'object' && !Array.isArray(req.body)) {
        return false;
    }
    res.set('X-QWED-Verified', 'false');
    res.set('X-QWED-Error', 'Empty or non-JSON body: cannot verify');
    res.status(422).json({
        error: 'QWED-UCP Verification Failed',
        message: 'Empty or non-JSON request body: cannot verify unparseable payload',
        code: 'UNPARSEABLE_REQUEST'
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
 */
function verifyCheckoutLocally(checkout) {
    const result = {
        verified: true,
        status: VERIFIED,
        guardsPassed: 0,
        guardsFailed: 0,
        details: [],
        error: null
    };

    // Guard 1: Currency (required)
    const currencyResult = verifyCurrency(checkout);
    addGuardResult(result, 'Currency Guard', currencyResult);

    // Guard 2: Totals Math
    const mathResult = verifyTotalsMath(checkout);
    addGuardResult(result, 'Money Guard', mathResult);

    // Guard 3: State Machine
    const stateResult = verifyState(checkout);
    addGuardResult(result, 'State Guard', stateResult);

    // Guard 4: Line Items
    const lineItemsResult = verifyLineItems(checkout);
    addGuardResult(result, 'Line Items Guard', lineItemsResult);

    return result;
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

// Currency Guard
function verifyCurrency(checkout) {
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

/** Round half up (away from zero on a tie) to the given minor units. */
function roundHalfUp(a, units) {
    if (a.exp >= -units) return a;
    const divisor = 10n ** BigInt(-units - a.exp);
    const negative = a.coef < 0n;
    const abs = negative ? -a.coef : a.coef;
    let q = abs / divisor;
    if (2n * (abs % divisor) >= divisor) q += 1n;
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
const describe = value => quoteForError(typeof value === 'string' ? value : String(JSON.stringify(value)));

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
function verifyTotalsMath(checkout) {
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
        ...checkDiscount(checkout, subtotal, discount, units),
        ...checkItemised(checkout, 'fulfillment', 'shipping', fulfillment, units),
        ...checkItemised(checkout, 'fee', 'fees', fee, units),
        ...checkTax(checkout, subtotal, discount, fulfillment, fee, tax, units),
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

function checkDiscount(checkout, subtotal, discount, units) {
    if (cmp(discount, subtotal) > 0) {
        return [failed(`discount ${show(discount)} exceeds subtotal ${show(subtotal)}`)];
    }
    const byRate = checkDiscountRate(checkout, subtotal, discount, units);
    const byItems = checkDiscountsApplied(checkout, discount, units);
    const findings = [...byRate.findings, ...byItems.findings];
    if (!byRate.checked && !byItems.checked && !findings.length && discount.coef !== 0n) {
        findings.push(unverifiable(`discount ${show(discount)} has no discount_rate or discounts.applied amounts`));
    }
    return findings;
}

/** { checked: whether a discount_rate was given, findings }: discount = rate x subtotal. */
function checkDiscountRate(checkout, subtotal, discount, units) {
    if (!given(checkout, 'discount_rate')) return { checked: false, findings: [] };
    const rate = parseRate(checkout.discount_rate);
    if (rate === null) {
        return { checked: true, findings: [unverifiable(`discount_rate ${describe(checkout.discount_rate)} is not a rate from 0 to 1`)] };
    }
    const expected = roundHalfUp(mul(subtotal, rate), units);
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

function checkTax(checkout, subtotal, discount, fulfillment, fee, tax, units) {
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
            const expected = roundHalfUp(mul(base, rate), units);
            if (!eq(expected, tax)) {
                findings.push(failed(`tax at rate ${show(rate)} of ${show(base)} is ${show(expected)}, not ${show(tax)}`));
            }
        }
    }
    for (const key of ['tax_lines', 'tax_breakdown']) {
        if (sources.includes(key)) findings.push(...checkTaxLines(key, checkout[key], base, tax, units));
    }
    return findings;
}

/** Each line is rate x base; the lines add up to the tax. */
function checkTaxLines(key, lines, base, tax, units) {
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
        const expected = roundHalfUp(mul(base, rate), units);
        if (!eq(expected, amount)) {
            findings.push(failed(`${key}[${i}] at rate ${show(rate)} of ${show(base)} is ${show(expected)}, not ${show(amount)}`));
        }
        amounts.push(amount);
    }
    return findings.concat(checkAmounts('tax', key, amounts, tax, units));
}

// State Guard - Verify checkout state
function verifyState(checkout) {
    const status = (checkout.status || '').toLowerCase();
    const validStatuses = ['incomplete', 'ready_for_complete', 'completed', 'failed', 'cancelled'];

    if (status && !validStatuses.includes(status)) {
        return failed(`Invalid status: ${status}`);
    }

    // completed -> order must exist
    if (status === 'completed' && !checkout.order) {
        return failed("Status is 'completed' but order is missing");
    }

    // non-incomplete -> line_items should exist
    if (status && status !== 'incomplete') {
        const lineItems = checkout.line_items || [];
        if (lineItems.length === 0) {
            return failed(`Status is '${status}' but line_items is empty`);
        }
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
function verifyLineItems(checkout) {
    const lineItems = checkout.line_items;
    if (isEmpty(lineItems)) return passed();
    if (!Array.isArray(lineItems)) return failed('line_items must be a list');

    const units = unitsOf(checkout);
    if (units === null) return unverifiable(`Unknown currency code: ${describe(checkout.currency)}`);

    const errors = [];
    const unproven = [];
    let calculated = ZERO;
    lineItems.forEach((item, i) => {
        const line = checkLine(item, i, units);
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
function checkLine(item, i, units) {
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
    const total = roundHalfUp(exact, units);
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

// Export for use in Express.js
module.exports = {
    createQWEDUCPMiddleware,
    shouldVerifyRequest,
    passedOnMessage,
    verifyCheckoutLocally,
    verifyCurrency,
    verifyTotalsMath,
    verifyState,
    verifyLineItems
};
