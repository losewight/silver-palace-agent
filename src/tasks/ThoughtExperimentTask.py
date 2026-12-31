"""假想实验 / 长期课题独立入口。"""
from ok.ui.qt.kit import icon

from src import task_settings
from src.daily_flow import battle_mode, stop_outcome
from src.daily_flow.modules import combat, thought_exp
from src.tasks.CombatTask import TIMEOUT, CombatTask


class ThoughtExperimentTask(CombatTask):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # ok.ui.qt.kit 没有 moon 图标；任务列表图标由 task_registry 的 'moon' 提供。
        self.icon = icon('scan')
        self.name = '假想实验'
        self.description = '自动推进长期课题并战斗；默认沿用当前搭档与反应釜，深层奖励默认不自动领取。按 F10 停止。'
        self.instructions = (
            '从大世界或主菜单开始，自动进入假想实验·长期课题并逐层挑战。按 F10 停止。'
            '书桌双选项会核对金色选中边框，只在「假想实验」被选中时按 F，否则滚动切换，多次仍未切到会停止避免误触。'
            '遇到双队伍/黑箱关卡会直接停止，不会盲点开始挑战。'
            '「自动领取深层奖励」默认关闭；开启后在大厅遇到深层奖励红点时按累计星数档位领取，结果不明会保留待核验记录并停止。'
            '窗口失焦、遮挡、手动操作或按 F10 停止并松开按键。'
        )
        for option in (combat.SINGLE, combat.FINISH):
            self.default_config.pop(option, None)
        self.default_config[thought_exp.CFG_MAX_LAYERS] = thought_exp.MAX_STAGE
        self.config_type[thought_exp.CFG_MAX_LAYERS] = {'min': 1, 'max': thought_exp.MAX_STAGE}
        self.default_config[thought_exp.CFG_CLAIM_REWARDS] = False
        self.default_config[TIMEOUT] = 900
        self.config_type[TIMEOUT] = {'min': 60, 'max': 3600}
        self.arrange_settings()

    def arrange_settings(self):
        task_settings.arrange(
            self,
            [thought_exp.CFG_MAX_LAYERS, thought_exp.CFG_CLAIM_REWARDS],
            [combat.ATTACK, combat.OPTIONAL['parry'], combat.OPTIONAL['dodge'], combat.LOCK_ONCE,
             '大招 Q', '技能 E', battle_mode.restore_option(self), TIMEOUT],
            descriptions={
                **combat.DESCRIPTIONS,
                thought_exp.CFG_MAX_LAYERS: '本轮最多挑战的长期课题层数（1~10）。',
                thought_exp.CFG_CLAIM_REWARDS: '开启后在假想实验大厅打开「深层奖励」并领取可领档位。',
            },
            tips={
                **combat.TIPS,
                thought_exp.CFG_MAX_LAYERS: '达到该层数或通关第 10 层后停止继续挑战；开启自动领取深层奖励时会先返回大厅领取再结束。',
                thought_exp.CFG_CLAIM_REWARDS: '默认关闭，避免误领未知奖励；开启后每笔领取前写入待核验记录，结果不明会保留记录并停止。',
            })

    def describe(self, outcome, info, run):
        from src.daily_flow.failure import Failure, Kind
        if isinstance(outcome, str):
            if outcome.startswith('长期课题完成'):
                return Failure(self.name, '本轮结束', Kind.FINISHED, outcome, '无需操作')
            if outcome.startswith('检测到双队伍/黑箱关卡'):
                return Failure(self.name, '备战检查', Kind.STOPPED, outcome,
                               '双队伍关卡（第 5 层起）暂未自动编队；如需手动挑战，请先配好搭档1和搭档2。')
        return stop_outcome.combat_result(self.name, outcome, info, run)

    def run_flow(self, native, lease, journal):
        return thought_exp.run_thought_exp(self, native, lease, journal)
