import assert from "node:assert/strict";
import {
    TURN_END_REASONS,
    classifySpeechError,
    classifyTurnError,
    createTurnContext,
    endTurn,
    isCurrentTurn,
    turnErrorMessage,
} from "../echobot/app/web/features/turn-lifecycle.js";

const firstTurn = createTurnContext("turn-one");
assert.equal(isCurrentTurn(firstTurn, firstTurn), true);
assert.equal(endTurn(firstTurn, TURN_END_REASONS.CLIENT_CANCELLED), true);
assert.equal(firstTurn.abortController.signal.aborted, true);
assert.equal(firstTurn.abortController.signal.reason, TURN_END_REASONS.CLIENT_CANCELLED);
assert.equal(isCurrentTurn(firstTurn, firstTurn), false);
assert.equal(endTurn(firstTurn, TURN_END_REASONS.TTS_FAILED), false);
assert.equal(classifyTurnError(new DOMException("aborted", "AbortError"), firstTurn), "client_cancelled");

const nextTurn = createTurnContext("turn-two");
assert.equal(isCurrentTurn(firstTurn, nextTurn), false);
assert.equal(isCurrentTurn(nextTurn, nextTurn), true);
assert.equal(classifyTurnError(new Error("provider-body-canary"), nextTurn), "llm_failed");
assert.equal(
    classifyTurnError(new Error("TTS provider cancelled request"), nextTurn),
    "provider_cancelled",
);
assert.equal(classifySpeechError(new Error("provider-body-canary")), "tts_failed");
assert.equal(classifySpeechError(new Error("TTS provider cancelled request")), "provider_cancelled");
const decodeError = new Error("private decoder detail");
decodeError.name = "EncodingError";
assert.equal(classifySpeechError(decodeError), "decode_failed");
const playbackError = new Error("private playback detail");
playbackError.name = "PlaybackError";
assert.equal(classifySpeechError(playbackError), "playback_failed");

const publicMessages = Object.values(TURN_END_REASONS).map(turnErrorMessage).join(" ");
for (const canary of [
    "provider-body-canary",
    "https://private-provider.invalid/v1",
    "sk-private-key-canary",
    "private-prompt-canary",
    "private-reference-canary",
    "D:/private/reference.wav",
    "ENV_SECRET_CANARY",
]) {
    assert.equal(publicMessages.includes(canary), false);
}

console.log("Turn lifecycle tests passed");
