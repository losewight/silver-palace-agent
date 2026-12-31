"""假想实验 / 长期课题自动化：从大世界或主菜单进入长期课题，自动推层、战斗并按需领取深层奖励。"""
from src.daily_flow import battle_mode
from src.daily_flow.contracts import ActionPlan
from src.daily_flow.frame_gate import FrameGate, read_frame
from src.daily_flow.key_runtime import check_key_runtime
from src.daily_flow.modules import combat
from src.daily_flow.modules.thought_exp_fight import ThoughtExpPlayer
from src.daily_flow.modules.thought_exp_vision import (
    DEEP_REWARD_BACK,
    LOBBY_REWARD_POS,
    PAGE_ARENA,
    PAGE_DEEP_REWARD,
    PAGE_DESK_PROMPT,
    PAGE_HOURGLASS,
    PAGE_LOADING,
    PAGE_LOBBY,
    PAGE_MAP_CARD,
    PAGE_MENU,
    PAGE_PREP,
    PAGE_REWARD_GOT,
    PAGE_SETTLE_FAIL,
    PAGE_SETTLE_WIN,
    PAGE_TODO,
    PAGE_UNKNOWN,
    PAGE_WORLD,
    classify_page,
    find_lobby_unlocked_cards,
    is_gold_button,
    is_reward_got,
    ocr_boxes,
)
from src.daily_flow.reconnect import monotonic
from src.daily_flow.template_match import Feature, unique_hit

CFG_MAX_LAYERS = '最大挑战层数'
CFG_CLAIM_REWARDS = '自动领取深层奖励'
REWARD_SCOPE = 'thought_exp_reward'
MAX_STAGE = 10
UNKNOWN_WAIT_SECONDS = 12.0
LOADING_WAIT_SECONDS = 45.0
ARENA_MAX_STEPS = 14
DESK_MAX_STEPS = 8
DESK_SCROLL_MAX = 4
SETTLE_STABLE_GAP = 6  # 结算按钮两次画面 y 差值不超过该像素才算稳定


class _ChangedBeforeClick(Exception):
    """光标悬停或按下前画面已变化，未发送本次点击。"""


def _make_hit(frame, features):
    """构造局部模板匹配函数，与 combat.frame_hit 使用相同的 sp_auto_ 模板命名。"""
    def hit(name, x, y, r, b, threshold=0.90):
        feature = Feature('sp_auto_' + name, (x / 1920, y / 1080, r / 1920, b / 1080))
        return unique_hit(frame, features, feature, threshold)

    return hit


def _guard_check(task, native, lease, deadline, *, check_exit=True):
    """统一的非阻塞安全检查：退出策略、租约、F10/暂停、总超时和窗口绑定。"""
    if check_exit:
        exit_policy = getattr(task, 'check_exit_policy', None)
        if exit_policy is not None:
            exit_policy()
    lease.assert_valid()
    check_key_runtime(task)
    if monotonic() >= deadline:
        raise RuntimeError('假想实验任务达到总超时')
    native.check()


def _claimable_near(frame, task, y, tolerance=12):
    """深层奖励面板里 y 附近是否仍有亮金的「领取」按钮。"""
    for text, (cx, cy), _ in ocr_boxes(frame, task, 340, 100, 600, 1040):
        if text == '领取' and 350 <= cx <= 590 and abs(cy - y) <= tolerance:
            if is_gold_button(frame, 400, cy - 16, 540, cy + 16,
                              min_channel=105.0, min_rg_diff=12.0):
                return True
    return False


def _claim_deep_rewards(task, native, lease, journal, read, guard):
    """在深层奖励面板逐档领取可领奖励；每笔先写待核验记录，结果不明立即停止并保留记录。"""
    record = journal.for_module(REWARD_SCOPE)
    if record.has_pending():
        return '深层奖励存在待核验记录，已跳过领取'
    features = task.executor.feature_set

    def view_of(frame):
        return classify_page(frame, task, _make_hit(frame, features))

    def wait_until(test, seconds):
        until = monotonic() + seconds
        while True:
            guard()
            frame = read()
            result = test(frame)
            if result is not None:
                return result
            if monotonic() >= until:
                return None
            task.sleep(.15)

    claimed = 0
    # 累计星数档位共 10 档（3..30 星），最多领取 10 次。
    for _ in range(10):
        guard()
        frame = read()
        view = view_of(frame)
        if view.page != PAGE_DEEP_REWARD or view.point is None:
            break
        point = view.point
        plan = ActionPlan(REWARD_SCOPE, 'claim', '深层奖励', '领取',
                          '已获得弹窗或可领按钮消失', mutating=True)
        token = record.begin(plan)

        def check_claim():
            guard()
            if getattr(native, 'point', None) is not None:
                fresh = read()
                fresh_view = view_of(fresh)
                if fresh_view.page != PAGE_DEEP_REWARD or fresh_view.point is None:
                    raise _ChangedBeforeClick
                if max(abs(fresh_view.point[0] - point[0]),
                       abs(fresh_view.point[1] - point[1])) > 8:
                    raise _ChangedBeforeClick
            guard()

        try:
            native.click_client('thought_exp_claim', point, check_claim)
        except _ChangedBeforeClick:
            if not record.withdraw_unsent(token):
                return f'已领取 {claimed} 档；点击前画面变化，但待核验记录未能撤回，请人工核对'
            continue

        def outcome(fresh):
            if is_reward_got(fresh, task):
                return 'got', fresh
            if (view_of(fresh).page == PAGE_DEEP_REWARD
                    and not _claimable_near(fresh, task, point[1])):
                return 'cleared', fresh
            return None

        seen = wait_until(outcome, 4.0)
        if seen is None:
            record.mark_uncertain(token, '未核实深层奖励到账或弹窗')
            return f'已领取 {claimed} 档；本次结果不明，已保留待核验记录'
        kind, _frame = seen
        if kind == 'got':
            def check_blank():
                guard()
                if getattr(native, 'point', None) is not None:
                    fresh = read()
                    if not is_reward_got(fresh, task):
                        raise _ChangedBeforeClick
                guard()

            try:
                native.click_client('thought_exp_reward_got', (960, 200), check_blank)
            except _ChangedBeforeClick:
                pass
            back = wait_until(lambda f: f if view_of(f).page == PAGE_DEEP_REWARD else None, 4.0)
            if back is None:
                record.mark_uncertain(token, '未核实深层奖励到账或弹窗')
                return f'已领取 {claimed} 档；本次结果不明，已保留待核验记录'
        record.confirm(token, plan.expected_effect)
        claimed += 1
        task.sleep(.25)

    guard()
    frame = read()
    if view_of(frame).page == PAGE_DEEP_REWARD:
        def check_back():
            guard()
            if getattr(native, 'point', None) is not None:
                fresh = read()
                if view_of(fresh).page != PAGE_DEEP_REWARD:
                    raise _ChangedBeforeClick
            guard()

        try:
            native.click_client('thought_exp_reward_back', DEEP_REWARD_BACK, check_back)
        except _ChangedBeforeClick:
            pass
        task.sleep(.6)
    return f'已领取 {claimed} 档深层奖励' if claimed else '无可领取深层奖励'


def run_thought_exp(task, native, lease, journal) -> str:
    """假想实验·长期课题主流程：导航、准备、推层战斗、结算和可选深层奖励。"""
    raw_layers = task.config.get(CFG_MAX_LAYERS, MAX_STAGE)
    max_layers = max(1, min(MAX_STAGE, int(MAX_STAGE if raw_layers is None else raw_layers)))
    claim_rewards = task.config.get(CFG_CLAIM_REWARDS, False) is True
    raw_timeout = task.config.get('总超时（秒）', 900)
    timeout_sec = min(3600, max(60, int(900 if raw_timeout is None else raw_timeout)))
    deadline = monotonic() + timeout_sec
    gate = FrameGate()
    features = task.executor.feature_set

    def guard():
        _guard_check(task, native, lease, deadline)

    def read():
        guard()
        frame = read_frame(gate, task, native, guard)
        if (getattr(frame, 'shape', ())[:2] != (1080, 1920)
                or task.executor.method.hwnd_window is not native.hwnd_window
                or native.hwnd_window.hwnd != native.target):
            raise RuntimeError('假想实验任务窗口或客户区发生变化')
        return frame

    def sample():
        frame = read()
        hit = _make_hit(frame, features)
        return frame, hit, classify_page(frame, task, hit)

    def click_page(action, point, page, *, tolerance=None, require_selected=False, require_dot=False):
        """点击前（含悬停落位后）复核新画面仍是同一页、同一目标，避免误触。"""
        def check():
            guard()
            if getattr(native, 'point', None) is not None:
                fresh = read()
                view = classify_page(fresh, task, _make_hit(fresh, features))
                if view.page != page:
                    raise _ChangedBeforeClick
                if require_selected and not view.selected_target:
                    raise _ChangedBeforeClick
                if require_dot and not view.dot:
                    raise _ChangedBeforeClick
                if tolerance is not None:
                    if view.point is None or max(abs(view.point[0] - point[0]),
                                                 abs(view.point[1] - point[1])) > tolerance:
                        raise _ChangedBeforeClick
            guard()

        try:
            native.click_client(action, point, check)
        except _ChangedBeforeClick:
            return False
        return True

    def click_settle_button(action, label, point, *, require_selected=False):
        def check():
            guard()
            if getattr(native, 'point', None) is not None:
                fresh = read()
                view = classify_page(fresh, task, _make_hit(fresh, features))
                if view.page != PAGE_SETTLE_WIN:
                    raise _ChangedBeforeClick
                target = view.buttons.get(label)
                if target is None or max(abs(target[0] - point[0]),
                                         abs(target[1] - point[1])) > 8:
                    raise _ChangedBeforeClick
                if require_selected and not view.selected_target:
                    raise _ChangedBeforeClick
            guard()

        try:
            native.click_client(action, point, check)
        except _ChangedBeforeClick:
            return False
        return True

    cleared = 0
    last_stage = None
    settle_pos = None
    unknown_since = None
    loading_since = None
    prep_wait_since = None
    arena_steps = 0
    desk_steps = 0
    desk_scrolls = 0
    rewards_checked_after_clear = False
    lobby_swipes = 0
    should_exit_after_win = False
    counted_this_settle = False
    reward_note = ''
    hourglass_retries = 0
    mode_checked = battle_mode.simple_seen(task, native)
    shown_stage = None
    shown_cleared = -1

    while True:
        frame, hit, view = sample()
        if view.page != PAGE_LOADING:
            loading_since = None
        if view.page != PAGE_UNKNOWN:
            unknown_since = None
        if view.page != PAGE_PREP:
            prep_wait_since = None
        if view.page != PAGE_SETTLE_WIN and counted_this_settle:
            counted_this_settle = False
        if view.stage is not None and view.stage != shown_stage:
            shown_stage = view.stage
            last_stage = view.stage
            task.info_set('当前关卡', f'长期课题·{last_stage}')
        if cleared != shown_cleared:
            shown_cleared = cleared
            task.info_set('已通关层数', f'{cleared}/{max_layers}')

        if view.page in (PAGE_WORLD, PAGE_MENU) and not mode_checked:
            if battle_mode.available():
                battle_mode.ensure_simple(task, native, lease, journal)
                mode_checked = True
                task.info_set('操作模式', '已确认简化模式')
                continue
            mode_checked = True

        if view.page == PAGE_REWARD_GOT:
            if not claim_rewards:
                return '出现「已获得」弹窗，未开启自动领取深层奖励，已安全停止'
            if click_page('thought_exp_reward_got', (960, 200), PAGE_REWARD_GOT):
                task.sleep(.6)
            else:
                task.sleep(.25)
            continue

        if view.page == PAGE_WORLD:
            guard()
            native.activity_keys(('esc',), .06, guard)
            task.sleep(.6)
            continue

        if view.page == PAGE_MENU:
            if view.point is not None:
                if click_page('thought_exp_todo', view.point, PAGE_MENU, tolerance=8):
                    task.sleep(.8)
                else:
                    task.sleep(.25)
                continue
            task.sleep(.35)
            continue

        if view.page == PAGE_TODO:
            if view.point is not None:
                if click_page('thought_exp_todo_entry', view.point, PAGE_TODO, tolerance=8):
                    task.sleep(.8)
                else:
                    task.sleep(.25)
                continue
            task.sleep(.35)
            continue

        if view.page == PAGE_MAP_CARD:
            if view.point is not None:
                if click_page('thought_exp_fast_travel', view.point, PAGE_MAP_CARD, tolerance=8):
                    task.sleep(1.5)
                else:
                    task.sleep(.25)
                continue
            task.sleep(.35)
            continue

        if view.page == PAGE_DESK_PROMPT:
            desk_steps += 1
            if desk_steps > DESK_MAX_STEPS:
                return '书桌交互未能在限定步数内进入假想实验，已停止'
            if view.selected_target:
                guard()
                native.activity_keys(('f',), .06, guard)
                desk_scrolls = 0
                task.sleep(1.5)
                continue
            if desk_scrolls >= DESK_SCROLL_MAX:
                return '书桌双选项未能切换到「假想实验」，已停止避免误触'
            native.point = None
            guard()
            # 实测滚轮 +1 上移高亮、-1 下移高亮；目标在上行优先 +1，下行优先 -1，重试兜底交替方向。
            if view.point is not None and desk_scrolls < 2:
                delta = 1 if view.point[1] < 560 else -1
            else:
                delta = -1 if desk_scrolls % 2 == 0 else 1
            native.scroll(960, 540, delta)
            guard()
            desk_scrolls += 1
            task.sleep(.5)
            continue

        if view.page == PAGE_LOBBY:
            if (claim_rewards and view.dot and not rewards_checked_after_clear
                    and not journal.for_module(REWARD_SCOPE).has_pending()):
                if click_page('thought_exp_reward_entry', LOBBY_REWARD_POS, PAGE_LOBBY, require_dot=True):
                    task.sleep(.8)
                    opened = False
                    until = monotonic() + 4.0
                    while monotonic() < until:
                        guard()
                        fresh = read()
                        fresh_view = classify_page(fresh, task, _make_hit(fresh, features))
                        if fresh_view.page == PAGE_DEEP_REWARD:
                            opened = True
                            break
                        if fresh_view.page == PAGE_REWARD_GOT:
                            break
                        task.sleep(.2)
                    if opened:
                        reward_note = _claim_deep_rewards(task, native, lease, journal, read, guard)
                    else:
                        reward_note = '未能打开深层奖励面板'
                    task.info_set('深层奖励', reward_note)
                    rewards_checked_after_clear = True
                    task.sleep(.3)
                    continue
                task.sleep(.25)
                continue
            if should_exit_after_win:
                summary = f'长期课题完成：本轮通关 {cleared} 层（最后关卡：{last_stage or "?"}）'
                if reward_note:
                    summary += f'；{reward_note}'
                return summary
            cards = find_lobby_unlocked_cards(frame)
            if cards:
                if click_page('thought_exp_card', cards[0], PAGE_LOBBY):
                    task.sleep(1.0)
                else:
                    task.sleep(.25)
                continue
            if lobby_swipes < 2:
                native.point = None
                guard()
                native.swipe(1500, 530, 450, 530, 600, .3)
                guard()
                lobby_swipes += 1
                task.sleep(.8)
                continue
            summary = f'未发现未满星或已解锁可挑战的长期课题（本轮已通关 {cleared} 层）'
            if reward_note:
                summary += f'；{reward_note}'
            return summary

        if view.page == PAGE_PREP:
            if view.two_team:
                return (f'检测到双队伍/黑箱关卡（长期课题·{view.stage or "?"}），'
                        '当前版本暂未实机适配，已安全停止')
            if view.point is not None:
                prep_wait_since = None
                if click_page('thought_exp_start', view.point, PAGE_PREP, tolerance=8):
                    arena_steps = 0
                    task.sleep(1.5)
                else:
                    task.sleep(.25)
                continue
            now = monotonic()
            if prep_wait_since is None:
                prep_wait_since = now
            if now - prep_wait_since >= 5.0:
                return f'「开始挑战」按钮未亮起（长期课题·{last_stage or "?"}），已安全停止'
            task.sleep(.35)
            continue

        if view.page == PAGE_ARENA:
            desk_steps = 0
            if arena_steps >= ARENA_MAX_STEPS:
                return '未能在场地内走到开启战斗沙漏前，已停止'
            guard()
            native.activity_keys(('w',), .6, guard, release_when=lambda: False)
            arena_steps += 1
            task.sleep(.25)
            continue

        if view.page == PAGE_HOURGLASS:
            guard()
            native.activity_keys(('f',), .06, guard)
            arena_steps = 0
            task.sleep(1.2)
            left_prompt = False
            wait_until = monotonic() + 5.0
            while monotonic() < wait_until:
                guard()
                fresh = read()
                fresh_view = classify_page(fresh, task, _make_hit(fresh, features))
                if fresh_view.page not in (PAGE_HOURGLASS, PAGE_ARENA):
                    left_prompt = True
                    break
                task.sleep(.25)
            if not left_prompt:
                hourglass_retries += 1
                if hourglass_retries >= 3:
                    return '按 F 后未能进入战斗，已安全停止'
                continue
            hourglass_retries = 0
            combat_res = combat.run_combat(task, native, lease, journal, player=ThoughtExpPlayer(task))
            task.info_set('最近战斗', str(combat_res))
            if (combat_res == ThoughtExpPlayer.gave_up
                    or any(key in str(combat_res) for key in
                           ('未确认战斗', '异常页', '目标类型发生变化', 'QTE'))):
                return f'假想实验战斗未确认，已安全停止（本轮已通关 {cleared} 层）：{combat_res}'
            task.sleep(.4)
            continue

        if view.page == PAGE_SETTLE_WIN:
            btns = view.buttons
            ref = btns.get('继续挑战') or btns.get('暂时离开')
            if ref is None:
                settle_pos = None
                task.sleep(.35)
                continue
            y = ref[1]
            if settle_pos is None or abs(y - settle_pos) > SETTLE_STABLE_GAP:
                settle_pos = y
                task.sleep(.35)
                continue
            settle_pos = None
            if not counted_this_settle:
                counted_this_settle = True
                cleared += 1
                rewards_checked_after_clear = False
                task.info_set('已通关层数', f'{cleared}/{max_layers}')
            done = (
                cleared >= max_layers
                or (last_stage is not None and last_stage >= MAX_STAGE)
                or ('继续挑战' not in btns)
                or (not view.selected_target)
            )
            if done:
                if claim_rewards and '暂时离开' in btns:
                    should_exit_after_win = True
                    if not click_settle_button('thought_exp_leave', '暂时离开', btns['暂时离开']):
                        return f'点击「暂时离开」前画面变化，已安全停止（本轮已通关 {cleared} 层）'
                    task.sleep(1.5)
                    continue
                summary = f'长期课题完成：本轮通关 {cleared} 层（最后关卡：{last_stage or "?"}）'
                if reward_note:
                    summary += f'；{reward_note}'
                return summary
            if not click_settle_button('thought_exp_continue', '继续挑战', btns['继续挑战'],
                                       require_selected=True):
                settle_pos = None
                task.sleep(.25)
                continue
            task.sleep(1.5)
            continue

        if view.page == PAGE_SETTLE_FAIL:
            return f'假想实验挑战失败，已安全停止（本轮已通关 {cleared} 层，当前关卡：{last_stage or "?"}）'

        if view.page == PAGE_DEEP_REWARD:
            if claim_rewards:
                reward_note = _claim_deep_rewards(task, native, lease, journal, read, guard)
                task.info_set('深层奖励', reward_note)
                rewards_checked_after_clear = True
                task.sleep(.3)
                continue
            if click_page('thought_exp_reward_back', DEEP_REWARD_BACK, PAGE_DEEP_REWARD):
                task.sleep(1.0)
            else:
                task.sleep(.25)
            continue

        if view.page == PAGE_LOADING:
            now = monotonic()
            if loading_since is None:
                loading_since = now
            if now - loading_since > LOADING_WAIT_SECONDS:
                return '假想实验加载超时，已停止'
            task.sleep(.5)
            continue

        if view.page == PAGE_UNKNOWN:
            now = monotonic()
            if unknown_since is None:
                unknown_since = now
            if now - unknown_since > UNKNOWN_WAIT_SECONDS:
                return '未识别到假想实验相关画面，已安全停止'
            task.sleep(.35)
            continue

        task.sleep(.35)
