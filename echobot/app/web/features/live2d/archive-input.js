export function validateLive2DArchiveFiles(files) {
    const selectedFiles = Array.from(files || []);
    if (selectedFiles.length !== 1) {
        return { file: null, error: "请一次只导入一个 ZIP 文件。" };
    }
    const [file] = selectedFiles;
    const name = String(file && file.name || "").trim();
    if (!name.toLowerCase().endsWith(".zip")) {
        return { file: null, error: "请选择 ZIP 格式的 Live2D 模型文件；暂不支持 RAR 或 7z。" };
    }
    if (file.webkitRelativePath) {
        return { file: null, error: "ZIP 导入不支持文件夹，请选择单个 ZIP 文件。" };
    }
    return { file, error: "" };
}
