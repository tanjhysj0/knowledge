"""#88：规则化正交维度分解器——零 LLM 调用，替代 QueryPlanner。

将问题拆解为 人物/时间/地点/行为 四个正交维度，每个维度生成独立子查询，
并行检索后通过 :func:`~app.services.retrieval.fusion.merge_hits` 去重合并。
维度抽取不到时退化为原问题单查询（与 StaticQueryPlanner 一致）。
"""
import re
from typing import Dict, List, Optional, Tuple

import jieba.posseg as pseg

from app.services.retrieval.planner import ALL_STRATEGIES, QueryPlan

# ---- 代词黑名单：jieba 常把代词标为 nr，需过滤 ----
_PRONOUN_BLACKLIST = frozenset({
    "他", "她", "它", "他们", "她们", "它们",
    "我", "你", "您", "我们", "你们", "大家", "自己",
    "谁", "什么人", "哪个人", "那位", "这位",
    "某人", "有人", "任何人", "所有人",
})

# ---- 悬疑小说常见角色称谓（jieba 常标为 n 而非 nr，需补充） ----
_COMMON_ROLE_WORDS = {
    "管家", "侦探", "警官", "警察", "探长", "律师", "检察官",
    "医生", "护士", "仆人", "女仆", "园丁", "司机", "厨师",
    "保镖", "老师", "教授", "学生", "记者", "编辑", "作家",
    "画家", "音乐家", "商人", "老板", "经理", "秘书", "会计",
    "法官", "犯人", "囚犯", "证人", "嫌疑人", "凶手",
    "邻居", "房东", "房客", "客人", "主人", "夫人", "太太",
    "小姐", "先生", "女士", "绅士", "贵族",
    "新郎", "新娘", "寡妇", "鳏夫", "孤儿",
    "神父", "牧师", "修女", "和尚", "道士",
}

# ---- 中文数字字符集 ----
_NUM_CHARS = r"零一二三四五六七八九十百千万亿两\d+"

# ---- 时间正则 ----

# 相对时间：三天前 / 几周后 / 数月之后 / 几天前 等
_RELATIVE_TIME_RE = re.compile(
    r"([" + _NUM_CHARS + r"]+|几|数)\s*"
    r"(天|周|星期|月|年|小时|分钟|秒钟)\s*"
    r"(前|后|之前|之后|以前|以后|来)"
    r"|(次日|翌日|第二天|第三天|前一天|头一天|当晚|当天|那天|那一天|隔天|隔日)"
    r"|(这\s*天|那\s*天|这\s*晚|那\s*晚)"
)

# 绝对时刻：凌晨两点 / 下午三点半 / 三点十五分 等
_ABSOLUTE_TIME_RE = re.compile(
    r"(凌晨|清晨|早上|上午|中午|下午|傍晚|晚上|夜里|半夜)\s*"
    r"([" + _NUM_CHARS + r"]+)\s*[点时]\s*"
    r"([" + _NUM_CHARS + r"]+)?\s*分?"
    r"|([" + _NUM_CHARS + r"]+)\s*[点时]\s*"
    r"([" + _NUM_CHARS + r"]+)?\s*分?"
)

# 模糊时间 / 事件时间：案发当晚 / 那天夜里 / 死亡当天 / 当时 等
_FUZZY_TIME_RE = re.compile(
    r"(案发|事发|事件发生|事故|谋杀|死亡|遇害|去世|出事)\s*"
    r"(当晚|那天|当天|当晚|夜里|晚上|那天夜里|时)"
    r"|(那天|那一天|那天晚上|那天夜里|那天早上|那天上午|那天下午)\s*(的)?"
    r"|(最后|最近|当时|那时|那时候|某天|有一天|某日)"
)

# 日期：X月X日 / X月X号 / 三月二日 等
_DATE_RE = re.compile(
    r"([" + _NUM_CHARS + r"]+)\s*月\s*"
    r"([" + _NUM_CHARS + r"]+)\s*[日号]"
)

_TIME_PATTERNS = (_RELATIVE_TIME_RE, _ABSOLUTE_TIME_RE, _FUZZY_TIME_RE, _DATE_RE)

# ---- 常见地点词（补充 jieba ns 可能漏标的室内/建筑空间词） ----
_COMMON_PLACE_WORDS = frozenset({
    "书房", "卧室", "客厅", "厨房", "花园", "走廊", "楼梯", "门口",
    "窗外", "阳台", "地下室", "阁楼", "浴室", "卫生间", "车库",
    "院子", "后院", "前院", "大厅", "餐厅", "办公室", "会议室",
    "楼上", "楼下", "隔壁", "对面", "附近", "旁边",
    "密室", "暗道", "地窖", "酒窖", "储藏室", "更衣室",
    "旅馆", "酒店", "医院", "学校", "教堂", "墓地", "码头",
    "火车站", "机场", "广场", "公园", "河边", "湖边", "海边",
})

# ---- 行为/动词短语 ----
_ACTION_PATTERNS = re.compile(
    r"(去过|来过|到过|去过|离开过|离开)"
    r"|(说过|谈起|提到|问过|告诉过|打听过|透露)"
    r"|(拿过|拿走|取出|放在|留在|扔在|藏在|埋在)"
    r"|(杀死|杀害|遇害|死亡|受伤|中毒|勒死|毒死|淹死|烧死|谋杀|杀|自尽|自杀)"
    r"|(见过面|碰面|遇到|遇见|碰到|看到|看见|听见|听到)"
    r"|(进入|出来|出去|回来|回去|过来|过去|上来|下去|逃出|闯入)"
    r"|(发生|出现|消失|找到|发现|知道|记得|忘记|隐瞒|欺骗)"
    r"|(打来|接到|拨出|打电话|写信|留言)"
)


class RulePlanner:
    """规则化正交维度分解器（零 LLM 调用）。

    将问题拆为 人物/时间/地点/行为 四个正交维度，每个维度生成独立子查询。
    任一维度抽取不到就跳过；所有维度都抽取不到时退化为原问题单查询。

    属性 ``_llm`` 设为占位符 ``object()``，阻止管线解析真实 LLM。
    """

    def __init__(self) -> None:
        """初始化：设置 ``_llm`` 为占位符以阻止管线解析真实 LLM。"""
        self._llm = object()  # 占位：阻止管线解析真实 LLM

    # ---- 公开接口 ----

    async def plan(
        self,
        question: str,
        history: Optional[List[Dict[str, str]]] = None,
    ) -> QueryPlan:
        """解析问题为 QueryPlan；维度缺失时降级为原问题单查询 + 全策略。

        注意：RulePlanner 不消费 ``history`` 参数（无 LLM 无法解析多轮指代），
        仅保留该参数以兼容 ``QueryPlanner`` 接口。
        """
        dimensions = self._decompose(question)
        if not dimensions:
            # 降级：原问题单查询 + 全策略
            return QueryPlan(
                sub_queries=[question],
                strategies=list(ALL_STRATEGIES),
            )
        sub_queries = [query_text for _, query_text in dimensions]
        # 原问题始终保留在 sub_queries 中，确保原始语义不丢失
        if question not in sub_queries:
            sub_queries = [question] + sub_queries
        return QueryPlan(
            sub_queries=sub_queries,
            strategies=list(ALL_STRATEGIES),
        )

    # ---- 维度分解 ----

    def _decompose(self, question: str) -> List[Tuple[str, str]]:
        """将问题拆解为维度列表 ``[(dim_name, query_text), ...]``。

        四个维度独立提取，互不影响。同查询文本去重（先出现的保留）。
        返回空列表时由 ``plan()`` 降级。
        """
        extractors = [
            self._extract_person_dim,
            self._extract_time_dim,
            self._extract_place_dim,
            self._extract_action_dim,
        ]
        dimensions: List[Tuple[str, str]] = []
        seen_queries: set = set()
        for extractor in extractors:
            result = extractor(question)
            if result is not None and result[1] not in seen_queries:
                dimensions.append(result)
                seen_queries.add(result[1])
        return dimensions

    # ---- 四个维度提取器 ----

    def _extract_person_dim(self, question: str) -> Optional[Tuple[str, str]]:
        """提取人物维度：jieba.posseg nr（人名）+ 常见角色称谓。"""
        words: List[str] = []
        for word, flag in pseg.cut(question):
            if flag == "nr" and len(word) >= 2 and word not in _PRONOUN_BLACKLIST:
                words.append(word)
        # jieba 常把角色称谓（管家/侦探等）标为 n 而非 nr，需补充
        for role in _COMMON_ROLE_WORDS:
            if role in question and role not in _PRONOUN_BLACKLIST:
                words.append(role)
        if not words:
            return None
        # 去重保留顺序
        unique: List[str] = []
        seen: set = set()
        for w in words:
            if w not in seen:
                unique.append(w)
                seen.add(w)
        return ("人物", " ".join(unique))

    def _extract_time_dim(self, question: str) -> Optional[Tuple[str, str]]:
        """提取时间维度：正则匹配中文时间表达式。"""
        time_exprs: List[str] = []
        for pattern in _TIME_PATTERNS:
            for match in pattern.finditer(question):
                time_exprs.append(match.group(0))
        if not time_exprs:
            return None
        # 去重并保留最长匹配（如"凌晨两点"优先于"凌晨"）
        unique = sorted(set(time_exprs), key=len, reverse=True)
        return ("时间", f"{' '.join(unique[:2])} 时间线")

    def _extract_place_dim(self, question: str) -> Optional[Tuple[str, str]]:
        """提取地点维度：jieba.posseg ns（地名）+ 常见地点词集合。"""
        words: set = set()
        for word, flag in pseg.cut(question):
            if flag == "ns" and len(word) >= 2:
                words.add(word)
        # 补充常见地点词（jieba 可能漏标短地点词如"书房"）
        for place in _COMMON_PLACE_WORDS:
            if place in question:
                words.add(place)
        if not words:
            return None
        return ("地点", f"{' '.join(sorted(words))} 位置")

    def _extract_action_dim(self, question: str) -> Optional[Tuple[str, str]]:
        """提取行为/事件维度：常见动词短语正则匹配。"""
        actions: List[str] = []
        for match in _ACTION_PATTERNS.finditer(question):
            actions.append(match.group(0))
        if not actions:
            return None
        # 有人物时组合成 "{人物} {行为}"，更有区分度
        person_result = self._extract_person_dim(question)
        if person_result:
            return ("行为", f"{person_result[1]} {' '.join(actions)}")
        return ("行为", " ".join(actions))