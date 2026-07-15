export const TURN_END_REASONS = Object.freeze({
    CLIENT_CANCELLED: "client_cancelled",
    PROVIDER_CANCELLED: "provider_cancelled",
    LLM_FAILED: "llm_failed",
    TTS_FAILED: "tts_failed",
    DECODE_FAILED: "decode_failed",
    PLAYBACK_FAILED: "playback_failed",
});

export function createTurnContext(turnId, AbortControllerClass = globalThis.AbortController) {
    if (!turnId) {
        throw new Error("Turn ID is required");
    }
    if (typeof AbortControllerClass !== "function") {
        throw new Error("AbortController is unavailable");
    }
    return {
        turnId,
        abortController: new AbortControllerClass(),
        endReason: "",
    };
}

export function endTurn(turnContext, reason) {
    if (!turnContext || turnContext.endReason) {
        return false;
    }
    turnContext.endReason = reason;
    turnContext.abortController.abort(reason);
    return true;
}

export function isCurrentTurn(turnContext, activeTurnContext) {
    return Boolean(
        turnContext
        && turnContext === activeTurnContext
        && !turnContext.endReason,
    );
}

export function classifyTurnError(error, turnContext) {
    if (turnContext && turnContext.endReason) {
        return turnContext.endReason;
    }
    if (error && error.name === "AbortError") {
        return TURN_END_REASONS.CLIENT_CANCELLED;
    }
    if (error && error.message === "TTS provider cancelled request") {
        return TURN_END_REASONS.PROVIDER_CANCELLED;
    }
    return TURN_END_REASONS.LLM_FAILED;
}

export function classifySpeechError(error) {
    if (error && error.message === "TTS provider cancelled request") {
        return TURN_END_REASONS.PROVIDER_CANCELLED;
    }
    if (error && error.name === "EncodingError") {
        return TURN_END_REASONS.DECODE_FAILED;
    }
    if (error && error.name === "PlaybackError") {
        return TURN_END_REASONS.PLAYBACK_FAILED;
    }
    return TURN_END_REASONS.TTS_FAILED;
}

export function turnErrorMessage(reason) {
    const messages = {
        [TURN_END_REASONS.CLIENT_CANCELLED]: "当前回复已取消",
        [TURN_END_REASONS.PROVIDER_CANCELLED]: "语音服务取消了本次合成",
        [TURN_END_REASONS.LLM_FAILED]: "LLM 服务暂时不可用",
        [TURN_END_REASONS.TTS_FAILED]: "TTS 服务暂时不可用",
        [TURN_END_REASONS.DECODE_FAILED]: "语音解码失败",
        [TURN_END_REASONS.PLAYBACK_FAILED]: "语音播放失败",
    };
    return messages[reason] || "当前回复失败";
}
