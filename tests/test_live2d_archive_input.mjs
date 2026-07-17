import assert from "node:assert/strict";
import test from "node:test";

import { validateLive2DArchiveFiles } from "../echobot/app/web/features/live2d/archive-input.js";

test("accepts one ZIP for drag or file input", () => {
    const file = { name: "model.ZIP", webkitRelativePath: "" };
    assert.deepEqual(validateLive2DArchiveFiles([file]), { file, error: "" });
});

test("rejects non-ZIP without producing an upload file", () => {
    const result = validateLive2DArchiveFiles([{ name: "model.rar", webkitRelativePath: "" }]);
    assert.equal(result.file, null);
    assert.match(result.error, /ZIP/);
});

test("rejects RAR with clear unsupported-format guidance", () => {
    const result = validateLive2DArchiveFiles([{ name: "model.rar", webkitRelativePath: "" }]);
    assert.equal(result.file, null);
    assert.match(result.error, /暂不支持 RAR 或 7z/);
});

test("rejects multiple files", () => {
    const result = validateLive2DArchiveFiles([{ name: "a.zip" }, { name: "b.zip" }]);
    assert.equal(result.file, null);
    assert.match(result.error, /一个 ZIP/);
});

test("rejects a folder entry", () => {
    const result = validateLive2DArchiveFiles([{ name: "model.zip", webkitRelativePath: "folder/model.zip" }]);
    assert.equal(result.file, null);
    assert.match(result.error, /文件夹/);
});
