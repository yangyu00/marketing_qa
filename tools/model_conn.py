import os
import sys
from datetime import datetime

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import aiohttp
import traceback
import asyncio
from typing import Callable, List
from config import llm_config


async def inner_model_api(sys_content: str, user_content: str, request_delay: int = 0):
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {llm_config['MODEL_KEY']}"
    }
    post_data = {
        "model": llm_config['MODEL_NAME'],
        "messages": [
            {"role": "system", "content": sys_content},
            {"role": "user", "content": user_content}
        ],
        "temperature": 0.5
    }

    conn = aiohttp.TCPConnector(verify_ssl=False)
    async with aiohttp.ClientSession(connector=conn) as client:
        retries = 3
        while retries > 0:
            try:
                await asyncio.sleep(request_delay)
                async with client.post(llm_config['BASE_URL'], json=post_data, headers=headers) as response:
                    res_data = await response.json()
                    res_data = res_data['choices'][0]['message']['content']

                break

            except asyncio.TimeoutError:
                print(f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} "
                      f"TimeoutError", flush=True)
                return ""
            except KeyError:
                print(f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} "
                      f"KeyError, 此时sys_content: {sys_content} "
                      f"此时user_content: {user_content} "
                      f"res_data: {res_data} ", flush=True)
                return ""
            except Exception as e:
                print(f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} "
                      f"大模型报错: {e}", flush=True)
                traceback.print_exc()
                return ""

            finally:
                retries -= 1

    return res_data


async def async_llm_batch_queries(model_api: Callable, sys_contents: List[str], user_contents: List[str],
                                  request_interval: int = 0):
    results = await asyncio.gather(*(model_api(sys_content, user_content, request_interval*i)
                                     for i, (sys_content, user_content) in enumerate(zip(sys_contents, user_contents))))
    return results


if __name__ == '__main__':
    ...
