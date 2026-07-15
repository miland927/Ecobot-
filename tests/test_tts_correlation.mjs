import assert from "node:assert/strict";
import {
    createOpaqueTurnId,
    createSpeechCorrelation,
    responseMatchesCorrelation,
} from "../echobot/app/web/features/tts/correlation.js";

const deterministicCrypto = {
    randomUUID() {
        return "123e4567-e89b-42d3-a456-426614174000";
    },
};

assert.equal(
    createOpaqueTurnId(deterministicCrypto),
    "123e4567-e89b-42d3-a456-426614174000",
);

const correlation = createSpeechCorrelation(deterministicCrypto);
assert.equal(correlation.turnId, "123e4567-e89b-42d3-a456-426614174000");
assert.equal(correlation.nextSegment(), 0);
assert.equal(correlation.nextSegment(), 1);
assert.equal(correlation.nextSegment(), 2);

const matchingResponse = {
    headers: new Headers({
        "X-EchoBot-Turn-ID": correlation.turnId,
        "X-EchoBot-Segment-Sequence": "2",
    }),
};
assert.equal(responseMatchesCorrelation(matchingResponse, correlation.turnId, 2), true);
assert.equal(responseMatchesCorrelation(matchingResponse, correlation.turnId, 1), false);
assert.equal(responseMatchesCorrelation(matchingResponse, "223e4567-e89b-42d3-a456-426614174000", 2), false);

console.log("TTS correlation tests passed");
