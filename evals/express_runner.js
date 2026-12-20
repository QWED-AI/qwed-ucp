'use strict';
/**
 * The Express half of the soundness eval: runs the code under check.
 *
 *     node evals/express_runner.js <middleware>/index.js < cases.json > express-results.json
 *
 * Reads the cases (`python -m evals.run --runner-cases`: [{ id, check,
 * input }]) on stdin and, for each `checkout` case, runs
 * verifyCheckoutLocally(input.checkout, options) and toVerificationContext
 * on the result. Writes what came back, with the Node version and the
 * middleware package's version:
 *
 *     { node, middleware_version, results: [{ id, status, accepted, error }] }
 *
 * It decides nothing: evals/run.py judges these results in a process that
 * runs none of the code under check. The middleware is the one under check;
 * this file is the evaluator's, never the release's.
 */

const entry = process.argv[2];
if (!entry) {
    console.error('usage: node evals/express_runner.js <middleware index.js>');
    process.exit(2);
}
const path = require('node:path');
const middleware = require(path.resolve(entry));
const { version } = require(path.join(path.dirname(path.resolve(entry)), 'package.json'));

function runCase({ id, input }) {
    const options = input.options || {};
    try {
        const result = middleware.verifyCheckoutLocally(input.checkout, {
            amountFormat: options.amount_format,
            specVersion: options.spec_version,
            roundingMode: options.rounding_mode,
        });
        const document = middleware.toVerificationContext(result);
        return {
            id,
            status: String(result.status),
            accepted: document.context.decision.admission === 'ADMIT',
            error: null,
        };
    } catch (error) {
        // A verifier that throws has accepted nothing; the eval counts it as an error.
        return { id, status: 'ERROR', accepted: false, error: String(error?.message || error) };
    }
}

const chunks = [];
process.stdin.on('data', chunk => chunks.push(chunk));
process.stdin.on('end', () => {
    const cases = JSON.parse(Buffer.concat(chunks).toString('utf8'));
    const results = cases.filter(c => c.check === 'checkout').map(runCase);
    process.stdout.write(JSON.stringify({ node: process.version, middleware_version: version, results }));
});
