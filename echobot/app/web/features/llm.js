import { DOM } from "../core/dom.js";

export function createLlmModule(deps) {
    const { addSystemMessage, requestJson, setRunStatus } = deps;
    let saving = false;

    function applyConfig(config) {
        const llm = config || {};
        DOM.llmBaseUrlInput.value = llm.base_url || "";
        DOM.llmModelInput.value = llm.model || "";
        DOM.llmApiKeyInput.value = "";
        DOM.llmApiKeyInput.placeholder = llm.api_key_configured
            ? "已配置；留空则保持不变"
            : "请输入 API Key";
        setDetail(llm.api_key_configured
            ? "API Key 已配置，不会回传到浏览器。"
            : "尚未配置有效的 API Key。"
        );
    }

    function requestPayload(apiKeyAction = null) {
        const apiKey = DOM.llmApiKeyInput.value.trim();
        return {
            base_url: DOM.llmBaseUrlInput.value.trim(),
            model: DOM.llmModelInput.value.trim(),
            api_key_action: apiKeyAction || (apiKey ? "replace" : "preserve"),
            api_key: apiKey || null,
        };
    }

    async function handleSave() {
        if (saving) {
            return;
        }
        saving = true;
        updateControls();
        setRunStatus("正在保存 LLM 配置...");
        try {
            const config = await requestJson("/api/web/llm", {
                method: "PUT",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify(requestPayload()),
            });
            applyConfig(config);
            setRunStatus("LLM 配置已保存并生效");
            addSystemMessage(`LLM 已切换为 ${config.model}`);
        } catch (error) {
            setDetail(error.message || String(error), true);
            setRunStatus(error.message || "LLM 配置保存失败");
        } finally {
            saving = false;
            updateControls();
        }
    }

    async function handleDeleteKey() {
        if (saving) {
            return;
        }
        saving = true;
        updateControls();
        setRunStatus("正在删除已保存的 API Key...");
        try {
            const config = await requestJson("/api/web/llm", {
                method: "PUT",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify(requestPayload("delete")),
            });
            applyConfig(config);
            setRunStatus("已从本机 .env 删除 API Key");
            addSystemMessage("已删除本机保存的 LLM API Key。");
        } catch (error) {
            setDetail(error.message || "删除 API Key 失败", true);
            setRunStatus(error.message || "删除 API Key 失败");
        } finally {
            saving = false;
            updateControls();
        }
    }

    async function handleTest() {
        if (saving) {
            return;
        }
        saving = true;
        updateControls();
        setDetail("正在测试连接...");
        setRunStatus("正在测试 LLM 连接...");
        try {
            await requestJson("/api/web/llm/test", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify(requestPayload()),
            });
            setDetail("连接成功，可以保存并开始聊天。", false, true);
            setRunStatus("LLM 连接测试成功");
        } catch (error) {
            setDetail(`连接失败：${error.message || error}`, true);
            setRunStatus(error.message || "LLM 连接测试失败");
        } finally {
            saving = false;
            updateControls();
        }
    }

    function setDetail(message, isError = false, isSuccess = false) {
        DOM.llmDetail.textContent = message;
        DOM.llmDetail.classList.toggle("is-error", isError);
        DOM.llmDetail.classList.toggle("is-success", isSuccess);
    }

    function updateControls() {
        [
            DOM.llmBaseUrlInput,
            DOM.llmModelInput,
            DOM.llmApiKeyInput,
            DOM.llmDeleteKeyButton,
            DOM.llmSaveButton,
            DOM.llmTestButton,
        ].forEach((element) => {
            element.disabled = saving;
        });
    }

    return {
        applyConfig,
        handleDeleteKey,
        handleSave,
        handleTest,
    };
}
