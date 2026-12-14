"""外部依赖降级闸门：失败后进入冷却期，冷却期内直接走降级，不再撞超时。

为什么需要它：硅基流动挂掉后，如果每条消息都照常发请求，用户每次都要
白等一整轮超时。闸门让"已确认挂了"的服务在 60 秒内被直接跳过，
冷却结束自动再试（自愈），无需人工干预。
"""

import logging
import time

logger = logging.getLogger(__name__)

# 冷却期时长（秒）。60s 是经验值：足够服务恢复，又不至于太久
COOLDOWN_SECONDS = 60.0


class CooldownGate:
    """冷却闸门：trip() 之后 is_down() 为 True，持续 COOLDOWN_SECONDS。"""

    def __init__(self, name: str):
        self.name = name
        self._down_until = 0.0  # monotonic 时间戳，0 表示从未熔断

    def is_down(self) -> bool:
        return time.monotonic() < self._down_until

    def trip(self, reason: str = ""):
        """熔断：记一条 warning（每次降级只记这一条），开启冷却期。"""
        self._down_until = time.monotonic() + COOLDOWN_SECONDS
        logger.warning(
            "外部依赖 [%s] 不可用%s，进入 %.0fs 冷却，期间走降级路径",
            self.name, f"（{reason}）" if reason else "", COOLDOWN_SECONDS,
        )

    def reset(self):
        """恢复：某次调用成功后调用，让下一轮请求正常发出。"""
        if self._down_until:
            logger.info("外部依赖 [%s] 已恢复，退出冷却", self.name)
        self._down_until = 0.0


# 嵌入服务（bge-m3）闸门：记忆检索/写入共用同一个
embedding_gate = CooldownGate("embedding")
