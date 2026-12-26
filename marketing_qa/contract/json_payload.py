"""公共契约层：模型返回质检结果的宽松 JSON 解析口径。

候选顺序（命中即停）：
1. 原文；
2. 全角分隔符归一（全角引号 / 全角冒号作结构字符）；
3. 值内裸半角引号转义（修复而非删除，保留判定说明原意）；
4. 从第一个 ``{`` 用 JSONDecoder 解码出的最短合法对象。

任何异常都返回空 dict，由业务线的 ``parse`` 降级为空结果；是否允许大批次
空结果由流水线的 ``MQ_MAX_EMPTY_QA_RATIO`` 判定，不在这里吞掉故障。
"""

from __future__ import annotations

import json
import re

_THINK_BLOCK = re.compile(r"<think>[\s\S]*?</think>")
_JSON_CODE_BLOCK = re.compile(r"```json\s*(.*?)\s*```", re.DOTALL)
# 值内裸引号修复：键与值起始引号作为 group(1)，值内容 group(2)，值结束引号 group(3)
_STRING_VALUE = re.compile(r'("(?:[^"\\]|\\.)*"\s*:\s*")(.*?)("\s*(?=[,}\]]))', re.DOTALL)


def _find_json_object(text: str):
    """取出最可能是模型 JSON 返回的片段，取不到返回 None。"""
    match = _JSON_CODE_BLOCK.search(text)
    if match:
        return match.group(1).strip()
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        return text[start:end + 1].strip()
    return None


def _normalize_delimiters(content: str) -> str:
    """全角引号 / 全角冒号作结构字符时归一为半角（作为兜底候选）。"""
    return content.replace("“", '"').replace("”", '"').replace("：", ":")


def _escape_inner_quotes(content: str) -> str:
    """转义字符串值内部未转义的半角引号，保留原文内容。"""
    def _repl(matched: re.Match) -> str:
        value = re.sub(r'(?<!\\)"', r'\"', matched.group(2))
        return matched.group(1) + value + matched.group(3)

    return _STRING_VALUE.sub(_repl, content)


def _candidates(content: str) -> list[str]:
    normalized = _normalize_delimiters(content)
    result = [content, normalized, _escape_inner_quotes(normalized)]
    try:
        decoded, _ = json.JSONDecoder().raw_decode(normalized[normalized.find("{"):])
        if isinstance(decoded, dict):
            result.append(json.dumps(decoded, ensure_ascii=False))
    except (ValueError, TypeError):
        pass
    return list(dict.fromkeys(result))


def extract_qa_payload(ori_input: str) -> dict:
    """宽松解析模型返回的 JSON 对象；任何异常都返回空 dict。"""
    text = _THINK_BLOCK.sub("", ori_input or "")
    content = _find_json_object(text)
    if content is None:
        return {}
    for candidate in _candidates(content):
        try:
            data = json.loads(candidate)
            if isinstance(data, dict):
                return data
        except (ValueError, TypeError):
            continue
    return {}
