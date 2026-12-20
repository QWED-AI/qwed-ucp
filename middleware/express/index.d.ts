/**
 * TypeScript definitions for qwed-ucp
 */

/** A guard's verdict, named as the Python TrustStatus values. */
export type TrustStatus = 'VERIFIED' | 'FAILED' | 'UNVERIFIABLE';

/** How a checkout's amounts are read. From your configuration, never from the checkout. */
export interface VerificationOptions {
    /**
     * 'minor' (default): signed integers in the currency's minor units, as UCP
     * defines them (5000 is 50.00 USD). 'decimal': the format before 0.7.0,
     * deprecated since 0.8.0 (a one-time process warning) and to be removed
     * in 1.0.0.
     */
    amountFormat?: 'minor' | 'decimal';
    /** UCP version read in the minor format (default '2026-08-25') */
    specVersion?: '2026-08-25' | '2026-04-08';
    /** How a computed amount is rounded (default 'half_up') */
    roundingMode?: 'half_up' | 'half_even' | 'down' | 'up';
}

/** The context a result was read in. */
export interface ReadingContext {
    amount_format: 'minor' | 'decimal';
    /** null in the decimal format, which follows no UCP version */
    spec_version: string | null;
    rounding_mode: 'half_up' | 'half_even' | 'down' | 'up';
    qwed_ucp_version: string;
}

export interface VerificationResult {
    verified: boolean;
    /** The most severe guard verdict */
    status: TrustStatus;
    guardsPassed: number;
    guardsFailed: number;
    details: GuardResult[];
    error: string | null;
    context: ReadingContext;
    /**
     * "sha256:" and the SHA-256 of the checkout's canonical JSON (RFC 8785),
     * as the Python verifier records it; null when the checkout has no
     * canonical encoding (NaN, a lone surrogate, a non-enumerable member,
     * nesting deeper than 64, a number beyond 2**53).
     */
    checkoutHash: string | null;
}

/** QWED Verification Context v1.0 (qwed-verification spec v1.0). */
export type VerificationContextVerdict = 'VERIFIED' | 'UNVERIFIABLE' | 'BLOCKED';
export type Admission = 'ADMIT' | 'DENY';

export interface VerificationContextDocument {
    spec_version: '1.0';
    object: { formal_statement: string };
    context: {
        interpretation: { dialect: string };
        proof: {
            verifier: 'qwed-ucp';
            verifier_version: string;
            configuration: {
                /** Money, State, Structure and Line Items Guard, in that order, as Python */
                guards: string[];
                amount_format?: 'minor' | 'decimal';
                spec_version?: string | null;
                rounding_mode?: string;
            };
            outcome_treatment: string;
        };
        evidence: {
            evidence: {
                checkout_hash: string | null;
                status: string | null;
                guards: { guard: string; status: string }[] | null;
            };
            /** "sha256:<hex>" when the verdict is VERIFIED, else null */
            proof_ref: string | null;
        };
        /** Gate on admission === 'ADMIT', never on the verdict. */
        decision: { admission: Admission };
    };
    /** FAILED is VERIFIED with admission DENY: the checkout was proven wrong. */
    verdict: VerificationContextVerdict;
}

export interface GuardResult {
    guard: string;
    verified: boolean;
    status: TrustStatus;
    error: string | null;
}

export interface GuardVerdict {
    verified: boolean;
    status: TrustStatus;
    error: string | null;
}

export interface MiddlewareOptions extends VerificationOptions {
    /**
     * Path fragments to verify (default: ['/checkout', '/checkout-sessions', '/payment', '/cart']).
     * A request is verified when one occurs anywhere in its full path (req.originalUrl),
     * compared without case. An array or Set; empty means the defaults; a bare string is refused.
     */
    verifyPaths?: readonly string[] | ReadonlySet<string>;
    /** HTTP methods to verify, without case (default: ['POST', 'PUT', 'PATCH']) */
    verifyMethods?: readonly string[] | ReadonlySet<string>;
    /**
     * Block request on verification failure (default: true). false lets failed
     * checkouts reach the handler and requires acknowledgeFailOpen: true.
     */
    blockOnFailure?: boolean;
    /** Required, exactly true, with blockOnFailure: false */
    acknowledgeFailOpen?: boolean;
    /** Callback when verification succeeds */
    onVerified?: (result: VerificationResult, req: any) => void;
    /** Callback when verification fails */
    onFailed?: (result: VerificationResult, req: any) => void;
}

/**
 * Minor format: an integer within +-(2^53 - 1) in minor units.
 * Decimal format: a finite number, or plain ASCII decimal text such as "8.25".
 */
export type Amount = number | string;

/** A fraction from 0 to 1: 0.0825 is 8.25%. */
export type Rate = number | string;

export interface ItemisedAmount {
    amount: Amount;
    [key: string]: unknown;
}

export interface Checkout {
    /**
     * Minor format: `version` is required and must be `specVersion`; without it
     * the checkout is UNVERIFIABLE. Decimal format: leave it out.
     */
    ucp?: { version?: string; [key: string]: unknown };
    currency?: string;
    status?: string;
    totals?: Total[];
    /** Required in the minor format: without it the checkout is FAILED (the subtotal has no basis). */
    line_items?: LineItem[];
    order?: any;
    /** Required (non-empty) when status is 'requires_escalation' */
    continue_url?: string;
    /** tax = tax_rate x the tax base */
    tax_rate?: Rate;
    /** Each line's amount = its rate x the tax base; the amounts add up to the tax */
    tax_lines?: { rate: Rate; amount: Amount }[];
    tax_breakdown?: { rate: Rate; amount: Amount }[];
    /** The amount tax is charged on; exact spelling only */
    tax_basis?: 'subtotal' | 'subtotal_after_discount' | 'subtotal_after_discount_plus_fulfillment';
    /** discount = discount_rate x subtotal */
    discount_rate?: Rate;
    discounts?: {
        codes?: string[];
        applied?: (ItemisedAmount & { allocations?: { path: string; amount: Amount }[] })[];
    };
    /** Itemised fees, adding up to the fee total */
    fees?: ItemisedAmount[] | ItemisedAmount;
    /** Itemised shipping, adding up to the fulfillment total */
    shipping?: ItemisedAmount[] | ItemisedAmount;
}

export interface Total {
    /** A well-known type, or (minor format) a business-defined one with display_text */
    type: 'subtotal' | 'tax' | 'discount' | 'items_discount' | 'fulfillment' | 'fee' | 'total' | (string & {});
    amount: Amount;
    display_text?: string;
    lines?: { display_text: string; amount: Amount }[];
}

export interface LineItem {
    id: string;
    quantity?: number;
    price?: Amount;
    total?: Amount;
    line_total?: Amount;
    item?: {
        price?: Amount;
        quantity_unit?: { unit: string; scale?: number; display_text: string };
    };
    totals?: Total[];
}

/**
 * Create Express.js middleware for QWED-UCP verification
 */
export function createQWEDUCPMiddleware(options?: MiddlewareOptions): (req: any, res: any, next: any) => void;

/**
 * Verify a checkout object locally
 */
export function verifyCheckoutLocally(checkout: Checkout, options?: VerificationOptions): VerificationResult;

/**
 * Verify the currency is a 3-letter code. Not run by verifyCheckoutLocally:
 * verifyStructure refuses everything this refuses.
 */
export function verifyCurrency(checkout: Checkout): GuardVerdict;

/**
 * Verify the checkout against the money fields of the UCP checkout schema,
 * as the Python Structure Guard (SchemaGuard) does
 */
export function verifyStructure(checkout: Checkout, options?: VerificationOptions): GuardVerdict;

/**
 * Verify totals add up correctly
 */
export function verifyTotalsMath(checkout: Checkout, options?: VerificationOptions): GuardVerdict;

/**
 * Verify checkout state is valid
 */
export function verifyState(checkout: Checkout, options?: VerificationOptions): GuardVerdict;

/**
 * Verify line items calculate correctly
 */
export function verifyLineItems(checkout: Checkout, options?: VerificationOptions): GuardVerdict;

/**
 * The result as a QWED Verification Context v1.0 document. Never throws: a
 * result whose fields are malformed or disagree is BLOCKED (a consistent
 * change is not detected; pass the result verifyCheckoutLocally returned,
 * unchanged). Gate on `document.context.decision.admission === 'ADMIT'`.
 */
export function toVerificationContext(result: VerificationResult): VerificationContextDocument;

/**
 * Alias for createQWEDUCPMiddleware
 */
export const middleware: typeof createQWEDUCPMiddleware;

/**
 * Alias for verifyCheckoutLocally
 */
export const verify: typeof verifyCheckoutLocally;
