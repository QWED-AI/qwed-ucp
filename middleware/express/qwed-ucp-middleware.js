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
        error: guardResult.error
    });
}

// Currency Guard
function verifyCurrency(checkout) {
    const currency = checkout.currency;

    if (!currency) {
        return { verified: false, error: 'Currency is required' };
    }

    if (typeof currency !== 'string' || currency.length !== 3) {
        return { verified: false, error: `Currency must be 3-letter ISO code, got: ${currency}` };
    }

    return { verified: true, error: null };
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

// Money Guard - Verify totals add up. Fails closed, as the Python MoneyGuard:
// a checkout with no totals, without a subtotal or a total, with an amount
// that is not plain decimal text, or with a type it does not know is refused.
function verifyTotalsMath(checkout) {
    const totals = checkout && checkout.totals;

    if (!Array.isArray(totals) || totals.length === 0) {
        return { verified: false, error: "Missing 'totals' array in checkout" };
    }

    const amounts = new Map();
    for (const entry of totals) {
        if (entry === null || typeof entry !== 'object' || Array.isArray(entry) || typeof entry.type !== 'string') {
            return { verified: false, error: 'Each total must be an object with a text type' };
        }
        const type = entry.type.toLowerCase();
        if (!TOTAL_TYPES.has(type)) {
            return { verified: false, error: `Unsupported total type: ${quoteForError(entry.type)}` };
        }
        if (amounts.has(type)) {
            return { verified: false, error: `Total type ${JSON.stringify(type)} appears more than once` };
        }
        const amount = parseAmount(entry.amount);
        if (amount === null) {
            return { verified: false, error: `Invalid amount for ${JSON.stringify(type)}: not plain decimal text` };
        }
        amounts.set(type, amount);
    }

    if (!amounts.has('subtotal')) {
        return { verified: false, error: "Missing 'subtotal' in totals array" };
    }
    if (!amounts.has('total')) {
        return { verified: false, error: "Missing 'total' in totals array" };
    }

    // Formula: Total = Subtotal - Discount + Fulfillment + Tax + Fee, worked
    // out exactly and compared exactly, with no tolerance.
    const zero = { coef: 0n, exp: 0 };
    const get = (type) => amounts.get(type) || zero;
    const parts = ['subtotal', 'discount', 'fulfillment', 'tax', 'fee', 'total'].map(get);
    const [subtotal, discount, fulfillment, tax, fee, total] = alignAmounts(parts);
    const exp = Math.min(...parts.map(a => a.exp));
    const calculated = subtotal - discount + fulfillment + tax + fee;

    if (calculated !== total) {
        return {
            verified: false,
            error: `Total mismatch: calculated ${formatAmount(calculated, exp)}, declared ${formatAmount(total, exp)}`
        };
    }

    return { verified: true, error: null };
}

// State Guard - Verify checkout state
function verifyState(checkout) {
    const status = (checkout.status || '').toLowerCase();
    const validStatuses = ['incomplete', 'ready_for_complete', 'completed', 'failed', 'cancelled'];

    if (status && !validStatuses.includes(status)) {
        return { verified: false, error: `Invalid status: ${status}` };
    }

    // completed -> order must exist
    if (status === 'completed' && !checkout.order) {
        return { verified: false, error: "Status is 'completed' but order is missing" };
    }

    // non-incomplete -> line_items should exist
    if (status && status !== 'incomplete') {
        const lineItems = checkout.line_items || [];
        if (lineItems.length === 0) {
            return { verified: false, error: `Status is '${status}' but line_items is empty` };
        }
    }

    return { verified: true, error: null };
}

// Line Items Guard - Verify line item calculations
function verifyLineItems(checkout) {
    const lineItems = checkout.line_items || [];
    // The Money Guard refuses totals that are not an array; read none here.
    const totals = Array.isArray(checkout.totals) ? checkout.totals : [];

    if (lineItems.length === 0) {
        return { verified: true, error: null };
    }

    let calculatedSubtotal = 0;

    for (const item of lineItems) {
        const quantity = item.quantity || 1;
        const price = item.price || (item.item && item.item.price) || 0;

        if (quantity < 1) {
            return { verified: false, error: `Item ${item.id}: quantity must be positive` };
        }

        calculatedSubtotal += price * quantity;
    }

    // Check against subtotal
    const subtotalEntry = totals.find(t => t.type === 'subtotal');
    if (subtotalEntry) {
        const declaredSubtotal = parseFloat(subtotalEntry.amount) || 0;
        const diff = Math.abs(calculatedSubtotal - declaredSubtotal);

        if (diff > 0.01) {
            return {
                verified: false,
                error: `Subtotal mismatch: line items sum to ${calculatedSubtotal.toFixed(2)}, but subtotal is ${declaredSubtotal.toFixed(2)}`
            };
        }
    }

    return { verified: true, error: null };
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
