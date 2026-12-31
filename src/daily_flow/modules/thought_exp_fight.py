"""假想实验 / 长期课题的限时战斗：复用公共战斗循环，只补充玩法自己的交接识别。"""
from src.daily_flow.modules import combat
from src.daily_flow.ocr import read_region_words as _read

HUD_TIMEOUT = '假想实验战斗画面未恢复，已松键，未确认战斗结果'


class ThoughtExpPlayer(combat.Player):
    """假想实验的限时战斗。只打眼前这一场，战后页面交回假想实验复核。"""
    place = '假想实验'
    quick = True
    frame_limit = 0.25
    gave_up = HUD_TIMEOUT

    def __init__(self, task=None):
        prompts = {}
        if task is not None:
            features = task.executor.feature_set
            if not all(features.feature_exists('sp_auto_' + k) for k in combat.HUD_NEEDS):
                raise RuntimeError('缺少本地限时战斗模板')
            prompts = combat.prompt_regions(features, task.config)
        super().__init__(prompts)

    def options(self, task):
        return {**super().options(task), combat.SINGLE: False, combat.FINISH: False}

    def handoff(self, frame, task):
        """只提示外层重新采样。结算横幅或退出历练提示都不能证明整趟流程已结束。"""
        if getattr(frame, 'shape', ())[:2] != (1080, 1920):
            return None
        banner = ''.join(_read(frame, task, 760, 190, 1160, 380))
        for text in ('挑战成功', '挑战失败', '即将进入下一假说'):
            if text in banner:
                return f'看到{text}，已松键，交回假想实验复核'
        if '开启历练' in ''.join(_read(frame, task, 40, 240, 260, 300)):
            return '看到开启历练，已松键，交回假想实验复核'
        return None
