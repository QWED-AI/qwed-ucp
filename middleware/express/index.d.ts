/**
 * TypeScript definitions for qwed-ucp
 */

/** A guard's verdict, named as the Python TrustStatus values. */
export type TrustStatus = 'VERIFIED' | 'FAILED' | 'UNVERIFIABLE';

export interface VerificationResult {
    verified: boolean;
    /** The most severe guard verdict */
    status: TrustStatus;
    guardsPassed: number;
    guardsFailed: number;
    details: GuardResult[];
    error: string | null;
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

export interface MiddlewareOptions {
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

/** A finite number, or plain ASCII decimal text such as "8.25". */
export type Amount = number | string;

/** A fraction from 0 to 1: 0.0825 is 8.25%. */
export type Rate = number | string;

export interface ItemisedAmount {
    amount: Amount;
    [key: string]: unknown;
}

export interface Checkout {
    currency?: string;
    status?: string;
    totals?: Total[];
    line_items?: LineItem[];
    order?: any;
    /** tax = tax_rate x the tax base */
    tax_rate?: Rate;
    /** Each line's amount = its rate x the tax base; the amounts add up to the tax */
    tax_lines?: { rate: Rate; amount: Amount }[];
    tax_breakdown?: { rate: Rate; amount: Amount }[];
    /** The amount tax is charged on; exact spelling only */
    tax_basis?: 'subtotal' | 'subtotal_after_discount' | 'subtotal_after_discount_plus_fulfillment';
    /** discount = discount_rate x subtotal */
    discount_rate?: Rate;
    discounts?: { codes?: string[]; applied?: ItemisedAmount[] };
    /** Itemised fees, adding up to the fee total */
    fees?: ItemisedAmount[] | ItemisedAmount;
    /** Itemised shipping, adding up to the fulfillment total */
    shipping?: ItemisedAmount[] | ItemisedAmount;
}

export interface Total {
    type: 'subtotal' | 'tax' | 'discount' | 'fulfillment' | 'fee' | 'total';
    amount: Amount;
}

export interface LineItem {
    id: string;
    quantity?: number;
    price?: Amount;
    total?: Amount;
    line_total?: Amount;
    item?: {
        price?: Amount;
    };
}

/**
 * Create Express.js middleware for QWED-UCP verification
 */
export function createQWEDUCPMiddleware(options?: MiddlewareOptions): (req: any, res: any, next: any) => void;

/**
 * Verify a checkout object locally
 */
export function verifyCheckoutLocally(checkout: Checkout): VerificationResult;

/**
 * Verify currency is valid ISO 4217
 */
export function verifyCurrency(checkout: Checkout): GuardVerdict;

/**
 * Verify totals add up correctly
 */
export function verifyTotalsMath(checkout: Checkout): GuardVerdict;

/**
 * Verify checkout state is valid
 */
export function verifyState(checkout: Checkout): GuardVerdict;

/**
 * Verify line items calculate correctly
 */
export function verifyLineItems(checkout: Checkout): GuardVerdict;

/**
 * Alias for createQWEDUCPMiddleware
 */
export const middleware: typeof createQWEDUCPMiddleware;

/**
 * Alias for verifyCheckoutLocally
 */
export const verify: typeof verifyCheckoutLocally;
