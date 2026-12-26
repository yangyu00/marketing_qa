"""大模型接口（OpenAI 兼容 /v1/chat/completions）。

- 配置由流水线的 transport_config 显式注入；
- 整个批次复用一个 aiohttp ClientSession（连接池）；
- 并发度按 MODEL_CONCURRENCY 在每次请求限流，与分块行数 BATCH_SIZE 解耦；
  跨进程配额由 CLI 注入本客户端、在请求级获取，常驻容器与 --once 补跑容器共享 token；
- 超时 / 网络异常按 MQ_MODEL_MAX_RETRIES 退避重试，耗尽或返回结构异常降级为空串；
"""

from __future__ import annotations

import asyncio
import logging
from typing import Callable, List

logger = logging.getLogger(__name__)


class ModelClient:
    """可调用的批次级模型客户端，用完需 await aclose()。"""

    def __init__(self, config: dict, quota=None, concurrency: int | None = None):
        self._config = config
        self._session = None
        # 唯一限流点：常驻由 cli 注入跨进程 token 配额（请求级），
        # 未注入时按显式传入的并发度回落进程内信号量
        limit = concurrency if concurrency is not None else config["MODEL_CONCURRENCY"]
        self._quota = quota if quota is not None else asyncio.Semaphore(max(1, int(limit)))

    async def _ensure_session(self):
        if self._session is None:
            import aiohttp  # 惰性导入：离线测试不依赖网络栈

            connector = aiohttp.TCPConnector(verify_ssl=False)
            timeout = aiohttp.ClientTimeout(total=float(self._config["MODEL_TIMEOUT_SECONDS"]))
            self._session = aiohttp.ClientSession(connector=connector, timeout=timeout)
        return self._session

    async def __call__(self, sys_content: str, user_content: str) -> str:
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self._config['MODEL_KEY']}",
        }
        post_data = {
            "model": self._config["MODEL_NAME"],
            "messages": [
                {"role": "system", "content": sys_content},
                {"role": "user", "content": user_content},
            ],
            "temperature": self._config["MODEL_TEMPERATURE"],
        }
        max_retries = max(1, int(self._config["MODEL_MAX_RETRIES"]))

        for attempt in range(1, max_retries + 1):
            try:
                async with self._quota:
                    session = await self._ensure_session()
                    async with session.post(
                        self._config["BASE_URL"], json=post_data, headers=headers
                    ) as response:
                        response.raise_for_status()
                        payload = await response.json()
                return payload["choices"][0]["message"]["content"]
            except (KeyError, IndexError, TypeError, ValueError) as exc:
                logger.error("模型返回结构异常（第 %d 次）: %s", attempt, exc)
                return ""
            except (asyncio.TimeoutError, TimeoutError):
                logger.warning("模型请求或配额等待超时（第 %d/%d 次），地址 %s",
                               attempt, max_retries, self._config["BASE_URL"])
            except Exception as exc:
                logger.warning("模型请求失败（第 %d/%d 次）: %s", attempt, max_retries, exc)

            if attempt < max_retries:
                await asyncio.sleep(min(2 ** (attempt - 1), 8))

        logger.error("模型请求重试耗尽（%d 次），降级为空串", max_retries)
        return ""

    async def aclose(self) -> None:
        if self._session is not None:
            await self._session.close()
            self._session = None


def make_model_api(config: dict, quota=None,
                   concurrency: int | None = None) -> ModelClient:
    return ModelClient(config, quota, concurrency=concurrency)


async def async_llm_batch_queries(model_api: Callable, sys_contents: List[str],
                                  user_contents: List[str]) -> list:
    return list(await asyncio.gather(*(model_api(sys_content, user_content)
                                       for sys_content, user_content
                                       in zip(sys_contents, user_contents))))
