export function createOpaqueTurnId(cryptoObject = globalThis.crypto) {
    if (cryptoObject && typeof cryptoObject.randomUUID === "function") {
        return cryptoObject.randomUUID();
    }
    if (!cryptoObject || typeof cryptoObject.getRandomValues !== "function") {
        throw new Error("Secure random turn IDs are unavailable");
    }
    const bytes = new Uint8Array(16);
    cryptoObject.getRandomValues(bytes);
    bytes[6] = (bytes[6] & 0x0f) | 0x40;
    bytes[8] = (bytes[8] & 0x3f) | 0x80;
    const hex = Array.from(bytes, (value) => value.toString(16).padStart(2, "0")).join("");
    return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}

export function createSpeechCorrelation(cryptoObject = globalThis.crypto) {
    let nextSegmentSequence = 0;
    return {
        turnId: createOpaqueTurnId(cryptoObject),
        nextSegment() {
            const segmentSequence = nextSegmentSequence;
            nextSegmentSequence += 1;
            return segmentSequence;
        },
    };
}

export function responseMatchesCorrelation(response, turnId, segmentSequence) {
    return response.headers.get("X-EchoBot-Turn-ID") === turnId
        && response.headers.get("X-EchoBot-Segment-Sequence") === String(segmentSequence);
}
