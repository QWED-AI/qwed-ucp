'use strict';
/**
 * The Express half of the soundness eval (evals/run.py starts it).
 *
 *     node evals/express_runner.js <path to the middleware's index.js>
 *
 * Reads the checkout cases as JSON on stdin ([{ id, options, checkout }],
 * options as the Python names them) and writes, for each, the result of
 * verifyCheckoutLocally and whether its Verification Context document
 * admits the checkout: [{ id, status, accepted, error }]. The middleware is
 * the one under check; this file is the evaluator's, never the release's.
 */

const entry = process.argv[2];
if (!entry) {
    console.error('usage: node evals/express_runner.js <middleware index.js>');
    process.exit(2);
}
const middleware = require(require('node:path').resolve(entry));

const chunks = [];
process.stdin.on('data', chunk => chunks.push(chunk));
process.stdin.on('end', () => {
    const cases = JSON.parse(Buffer.concat(chunks).toString('utf8'));
    const results = cases.map(({ id, options = {}, checkout }) => {
        try {
            const result = middleware.verifyCheckoutLocally(checkout, {
                amountFormat: options.amount_format,
                specVersion: options.spec_version,
                roundingMode: options.rounding_mode,
            });
            const document = middleware.toVerificationContext(result);
            return {
                id,
                status: result.status,
                accepted: document.context.decision.admission === 'ADMIT',
                error: null,
            };
        } catch (error) {
            // A verifier that throws has accepted nothing; the eval counts it as an error.
            return { id, status: 'ERROR', accepted: false, error: String((error && error.message) || error) };
        }
    });
    process.stdout.write(JSON.stringify(results));
});
