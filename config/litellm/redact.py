"""Bỏ tham số của lời gọi MCP trước khi LiteLLM ghi log hay gửi trace.

turn_off_message_logging che câu hỏi và câu trả lời nhưng không che phần này, trong đó có mã khách, số tiền và lý do của yêu cầu hạn mức."""
from litellm.integrations.custom_logger import CustomLogger


def clean(kwargs):
    standard = kwargs.get("standard_logging_object") or {}
    for holder in (kwargs, standard.get("metadata") or {}, (kwargs.get("litellm_params") or {}).get("metadata") or {}):
        call = holder.get("mcp_tool_call_metadata")
        if isinstance(call, dict) and "arguments" in call:
            holder["mcp_tool_call_metadata"] = {**call, "arguments": {}}
    return kwargs


class Redact(CustomLogger):
    def logging_hook(self, kwargs, result, call_type):
        return clean(kwargs), result

    async def async_logging_hook(self, kwargs, result, call_type):
        return clean(kwargs), result


def failure(kwargs, response, start, end):
    """logging_hook không chạy khi lời gọi lỗi. Nhánh lỗi gọi lần lượt theo failure_callback, nên hàm này đứng trước langfuse."""
    clean(kwargs)


redact = Redact()
