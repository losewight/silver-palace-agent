"""《红藤秘弈》MC 策略内核的数据结构。

移植自本机 redvine_auto 项目（models.py），保留牌面、修正规则与出牌计划结构。
内核内部牌型名沿用原项目（四条/三条/同花顺）；与 ok-sp 牌型名（四家族/三方/族中秘闻）
的转换只在 mc_adapter 进行。纯数据，不导入平台或界面模块。
"""
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

SUITS: Tuple[str, ...] = ("R", "S", "F", "M")
SUIT_SYMBOL: Dict[str, str] = {"R": "🌹", "S": "❄", "F": "🪶", "M": "☾"}

RANKS: Tuple[str, ...] = ("A", "2", "3", "4", "5", "6", "7", "8", "9", "10", "J", "Q", "K")
RANK_ORDER: Dict[str, int] = {
    "2": 2, "3": 3, "4": 4, "5": 5, "6": 6, "7": 7, "8": 8,
    "9": 9, "10": 10, "J": 11, "Q": 12, "K": 13, "A": 14,
}
RANK_POINTS: Dict[str, int] = {
    "2": 2, "3": 3, "4": 4, "5": 5, "6": 6, "7": 7, "8": 8,
    "9": 9, "10": 10, "J": 10, "Q": 10, "K": 10, "A": 11,
}


@dataclass(frozen=True)
class Card:
    rank: str
    suit: str
    slot: int = -1
    raised: bool = False

    @property
    def points(self) -> int:
        return RANK_POINTS[self.rank]

    @property
    def order(self) -> int:
        return RANK_ORDER[self.rank]

    def __str__(self) -> str:
        return f"{self.rank}{SUIT_SYMBOL.get(self.suit, self.suit)}"

    def key(self) -> Tuple[str, str]:
        return (self.rank, self.suit)


@dataclass
class HandTypeStats:
    name: str
    base_rumor: int
    base_cred: float
    level: int = 1
    verified: bool = True


@dataclass
class ModifierState:
    bloodline_crown: bool = False     # 血亲之冠: 同族 +60 传闻
    twin_crown: bool = False          # 孪生之冠: 含成对类型 +50 传闻
    tacit_crown: bool = False         # 默契之冠: 含双发类型 +60 传闻
    inherit_crown: bool = False       # 承继之冠: 含连环类型 +60 传闻
    conspirator: bool = False         # 同谋: 每名知情者 +3 可信度
    mutual_exclusion: bool = False    # 互斥集: 可计分牌>=2张且点数各不相同 +60 传闻
    jump: bool = False                # 跳跃: 五张不同点数，相邻点数最多隔一档也算连环
    silver_growth: int = 0            # 白银生长份数 (每回合结束 +4 线索)
    insider_count: int = 0            # 当前知情者数量 (0..insider_cap)
    insider_cap: int = 5              # 知情者上限
    global_euphoria: bool = False     # 愉悦全局 ×1.5 — 仅在确认全局生效时设置
    euphoria_count: int = 0
    extra_rumor_flat: int = 0
    extra_cred_flat: int = 0
    owned_rules: Dict[str, int] = field(default_factory=dict)  # 规则 id -> 份数
    rule_stacks: Dict[str, int] = field(default_factory=dict)  # 成长类知情者已累计的数值
    insider_slots: List[Dict[str, Any]] = field(default_factory=list)  # 按槽位顺序结算
    hand_levels: Dict[str, HandTypeStats] = field(default_factory=lambda: {
        "散证": HandTypeStats("散证", 10, 1, 1, verified=True),
        "成对": HandTypeStats("成对", 30, 2, 1, verified=True),
        "双发": HandTypeStats("双发", 40, 2, 1, verified=True),
        "三条": HandTypeStats("三条", 40, 3, 1, verified=True),
        "同族": HandTypeStats("同族", 50, 6, 1, verified=True),
        "连环": HandTypeStats("连环", 40, 4, 1, verified=True),
        "三二互证": HandTypeStats("三二互证", 60, 6, 1, verified=True),
        "四条": HandTypeStats("四条", 80, 8, 1, verified=True),
        "同花顺": HandTypeStats("同花顺", 100, 10, 1, verified=True),
    })

    def upgrade(self, hand_name: str, rumor_delta: int, cred_delta: int) -> None:
        st = self.hand_levels[hand_name]
        st.base_rumor += rumor_delta
        st.base_cred += cred_delta
        st.level += 1


@dataclass
class HandEval:
    hand_name: str
    scoring_cards: List[Card]
    base_rumor: int
    base_cred: float
    rumor_total: int
    cred_total: float
    score: int
    verified: bool


@dataclass
class MovePlan:
    action: str  # "play" or "discard"
    slots: List[int]
    cards: List[Card]
    expected_score: float
    hand_name: str
    is_lethal: bool
    reason: str
    verified: bool = True
