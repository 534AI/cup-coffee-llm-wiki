"""LLM 连接参数统一配置（OpenAI 兼容接口）。

设计目的：
- 所有模块（ingest / retriever / bot）共用同一份 .env 配置，避免各处硬编码。
- 部分模型（如 TokenHub 上的 kimi 系列）只接受 temperature=1，
  传 0 或 0.3 会返回 400「only 1 is allowed」。本模块按模型名自动适配，
  也允许用 .env 的 LLM_TEMPERATURE 显式覆盖。

用法：
    from llmconf import llm_params, llm_temperature
    kwargs = llm_params()                 # {model, api_key, base_url}
    temperature = llm_temperature(0.3)    # 推荐值，kimi 自动升为 1.0
"""

import os

# 只允许固定 temperature 的模型关键词（命中即强制 1.0）
_FIXED_TEMP_1_MODELS = ("kimi",)


def llm_params() -> dict:
    """返回 ChatOpenAI 的通用连接参数（不含 temperature / max_tokens）。"""
    return {
        "model": os.getenv("LLM_MODEL", "hy3"),
        "api_key": os.getenv("LLM_API_KEY"),
        "base_url": os.getenv("LLM_BASE_URL", "https://tokenhub.tencentmaas.com/v1"),
    }


def llm_temperature(preferred: float = 0.3) -> float:
    """按模型限制返回可用 temperature。

    优先级：
    1. .env 中显式设置 LLM_TEMPERATURE（数值非法时忽略并回退）
    2. 模型名含 kimi 等仅支持 1 的关键词 → 1.0
    3. 否则使用调用方给出的推荐值 preferred
    """
    explicit = os.getenv("LLM_TEMPERATURE", "").strip()
    if explicit:
        try:
            return float(explicit)
        except ValueError:
            pass
    model = os.getenv("LLM_MODEL", "").lower()
    if any(k in model for k in _FIXED_TEMP_1_MODELS):
        return 1.0
    return preferred
