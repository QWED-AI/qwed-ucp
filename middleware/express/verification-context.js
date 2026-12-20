/**
 * A QWED Verification Context v1.0 document for verifyCheckoutLocally's
 * result (#80), as src/qwed_ucp/verification_context.py builds it for the
 * Python verifier: the same statement, interpretation, outcome treatment,
 * checkout hash, verdict and admission for the same checkout and context.
 * The proof layer says which implementation ran and its guards (Express
 * runs a Currency Guard where Python runs a Structure Guard), so the two
 * documents' proof_refs differ.
 *
 * FAILED is VERIFIED with admission DENY (the spec has no FAILED);
 * UNVERIFIABLE is UNVERIFIABLE; only VERIFIED is ADMIT. Gate on
 * `context.decision.admission === 'ADMIT'`, never on the verdict.
 *
 * The result's fields are checked for form and consistency only: anything
 * this release does not record, or that disagrees, gives a BLOCKED
 * document. A change that stays consistent (another supported context or
 * well-formed hash) or a result built by hand is not detected: build the
 * document from the result verifyCheckoutLocally returned, unchanged. No
 * error text and no value of the checkout is copied in.
 */

'use strict';

const { sha256Ref } = require('./canonical');

const PACKAGE_VERSION = require('./package.json').version;
const SPEC_VERSION = '1.0';
const VERIFIER = 'qwed-ucp';
const IMPLEMENTATION = 'express';
const GUARDS = ['Currency Guard', 'Money Guard', 'State Guard', 'Line Items Guard'];
const OUTCOME_TREATMENT =
    'FAILED is VERIFIED with admission DENY; UNVERIFIABLE, UNSUPPORTED and PARTIAL ' +
    'are UNVERIFIABLE; ENGINE_ERROR and QUARANTINED are BLOCKED; only VERIFIED is ADMIT';
const VERDICTS = { VERIFIED: 'VERIFIED', FAILED: 'VERIFIED', UNVERIFIABLE: 'UNVERIFIABLE' };
const SEVERITY = ['FAILED', 'UNVERIFIABLE', 'VERIFIED'];
const SPEC_VERSIONS = new Set(['2026-04-08', '2026-08-25']);
const ROUNDING_MODES = new Set(['half_up', 'half_even', 'down', 'up']);
const CONTEXT_KEYS = ['amount_format', 'qwed_ucp_version', 'rounding_mode', 'spec_version'];
const HASH = /^sha256:[0-9a-f]{64}$/;

function formalStatement(context) {
    if (!context) {
        return "The checkout's amounts, line items and state follow UCP as qwed-ucp reads them.";
    }
    const reading = context.amount_format === 'minor'
        ? `follow UCP ${context.spec_version}, amounts in signed integer minor units`
        : "follow qwed-ucp's decimal format (positive decimal major units, as before 0.7.0; no UCP version)";
    return `The checkout's amounts, line items and state ${reading}; ` +
        `computed amounts are rounded ${context.rounding_mode}.`;
}

function interpretation(context) {
    if (!context) return { dialect: 'unknown reading context' };
    if (context.amount_format === 'minor') {
        return { dialect: `UCP ${context.spec_version}, signed integer minor units` };
    }
    return { dialect: 'qwed-ucp decimal, positive major units' };
}

const own = (object, key) => Object.prototype.hasOwnProperty.call(object, key) ? object[key] : undefined;

/** The context a result records, if it is exactly what this release records. */
function readingContext(recorded) {
    if (recorded === null || typeof recorded !== 'object' || Array.isArray(recorded)) return null;
    const keys = Object.keys(recorded);
    if (keys.length !== CONTEXT_KEYS.length || !CONTEXT_KEYS.every(key => keys.includes(key))) return null;
    const format = own(recorded, 'amount_format');
    const spec = own(recorded, 'spec_version');
    const rounding = own(recorded, 'rounding_mode');
    if (own(recorded, 'qwed_ucp_version') !== PACKAGE_VERSION) return null;
    if (!ROUNDING_MODES.has(rounding)) return null;
    if (format === 'minor' ? !SPEC_VERSIONS.has(spec) : !(format === 'decimal' && spec === null)) {
        return null;
    }
    return { amount_format: format, spec_version: spec, rounding_mode: rounding };
}

/** The guards' names and statuses, if they are verifyCheckoutLocally's. */
function guardStatuses(details) {
    if (!Array.isArray(details) || details.length !== GUARDS.length) return null;
    const statuses = [];
    for (let i = 0; i < GUARDS.length; i++) {
        const entry = details[i];
        if (entry === null || typeof entry !== 'object') return null;
        const status = own(entry, 'status');
        if (own(entry, 'guard') !== GUARDS[i] || !Object.prototype.hasOwnProperty.call(VERDICTS, status)) {
            return null;
        }
        const verified = own(entry, 'verified');
        if (typeof verified !== 'boolean' || (status === 'VERIFIED') !== verified) return null;
        statuses.push({ guard: GUARDS[i], status });
    }
    return statuses;
}

function buildDocument({ context, status, guards, checkoutHash, verdict, admission }) {
    const configuration = { implementation: IMPLEMENTATION, guards: GUARDS.slice() };
    if (context) {
        configuration.amount_format = context.amount_format;
        configuration.spec_version = context.spec_version;
        configuration.rounding_mode = context.rounding_mode;
    }
    const statement = formalStatement(context);
    const vcContext = {
        interpretation: interpretation(context),
        proof: {
            verifier: VERIFIER,
            verifier_version: PACKAGE_VERSION,
            configuration,
            outcome_treatment: OUTCOME_TREATMENT,
        },
        evidence: { evidence: { checkout_hash: checkoutHash, status, guards } },
        decision: { admission },
    };
    const proofRef = verdict === 'VERIFIED'
        ? sha256Ref({ formal_statement: statement, context: vcContext })
        : null;
    vcContext.evidence.proof_ref = proofRef;
    return {
        spec_version: SPEC_VERSION,
        object: { formal_statement: statement },
        context: vcContext,
        verdict,
    };
}

function blocked(context = null, status = null) {
    return buildDocument({
        context, status, guards: null, checkoutHash: null, verdict: 'BLOCKED', admission: 'DENY',
    });
}

/**
 * The Verification Context v1.0 document for `result`, from
 * verifyCheckoutLocally. Never throws: what cannot be stated is BLOCKED.
 */
function toVerificationContext(result) {
    try {
        if (result === null || typeof result !== 'object') return blocked();
        const context = readingContext(own(result, 'context'));
        const status = own(result, 'status');
        if (!context || !Object.prototype.hasOwnProperty.call(VERDICTS, status)) return blocked(context);
        const guards = guardStatuses(own(result, 'details'));
        const checkoutHash = own(result, 'checkoutHash');
        if (!guards || typeof checkoutHash !== 'string' || !HASH.test(checkoutHash)) {
            return blocked(context, status);
        }
        // The status is the guards' most severe, and verified says the same.
        const worst = guards.reduce((w, g) => SEVERITY.indexOf(g.status) < SEVERITY.indexOf(w) ? g.status : w,
            'VERIFIED');
        if (status !== worst || (own(result, 'verified') === true) !== (status === 'VERIFIED')) {
            return blocked(context, status);
        }
        return buildDocument({
            context, status, guards, checkoutHash,
            verdict: VERDICTS[status],
            admission: status === 'VERIFIED' ? 'ADMIT' : 'DENY',
        });
    } catch {
        // Fail closed: whatever the result holds (a getter that throws, a
        // proxy), what cannot be stated is BLOCKED, never an error.
        return blocked();
    }
}

module.exports = { toVerificationContext, GUARDS };
