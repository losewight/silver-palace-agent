"""常驻取帧任务：开启「启用模糊」后让 executor 持续取帧，使 blur_area 的模糊叠加保持刷新。

ok-script 的 blur 叠加依赖 executor 取帧来刷新；本任务持续取帧、
不识别、不输入，默认启用但不在任务列表显示，避免打扰用户。
"""
import time

from ok import TriggerTask

POLL = .2  # 关闭模糊时，多久看一次是否又开启了


class FramePumpTask(TriggerTask):
    requires_foreground = False

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = '模糊保持'
        self.description = '持续取帧以刷新 UID 模糊叠加（无识别、无输入）。'
        self.visible = False
        self.default_config['_enabled'] = True

    def should_trigger(self):
        blur = self.executor.blur_overlay_processor
        if blur is None:
            return False
        if blur.enabled():
            last_submitted = getattr(blur, 'last_submitted', 0)
            if getattr(blur, 'visible', False) and last_submitted > 0:
                interval = max(0.0, float(blur.interval()))
                remain = interval - (time.monotonic() - last_submitted)
                if remain > 0:
                    self.trigger_interval = min(interval, max(0.05, remain))
                    super().should_trigger()
                    return False
            self.trigger_interval = 0  # 到期或刚开启/切回游戏：尽快取帧刷新遮挡
            return True
        self.trigger_interval = POLL
        super().should_trigger()  # 记录这次检查的时间，执行器空闲时按它决定等多久
        return blur.overlay_active  # 刚关闭模糊：再取一张画面，让框架清除遮挡

    def run(self):
        # TaskExecutor.execute() 在 cycled 时已先取帧并喂给 blur_overlay_processor；
        # 仅在缺少新鲜帧时补取一帧，避免同轮双倍抓帧。
        executor = self.executor
        last_time = getattr(executor, '_last_frame_time', 0)
        if executor.nullable_frame() is None or time.time() - last_time >= 0.2:
            self.next_frame()
        return False  # 保持轮转，不结束
