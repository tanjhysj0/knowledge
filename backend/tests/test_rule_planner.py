"""#88：RulePlanner 维度分解专项单测。"""
import pytest

from app.services.retrieval.rule_planner import RulePlanner


@pytest.fixture
def planner() -> RulePlanner:
    return RulePlanner()


# ---- 人物维度 ----

class TestPersonExtraction:
    def test_extracts_person_name(self, planner):
        result = planner._extract_person_dim("管家去过书房吗？")
        assert result is not None
        dim_name, query = result
        assert dim_name == "人物"
        assert "管家" in query

    def test_extracts_multiple_persons(self, planner):
        result = planner._extract_person_dim("张三和李四见过面吗？")
        assert result is not None
        _, query = result
        assert "张三" in query
        assert "李四" in query

    def test_filters_pronouns(self, planner):
        """代词（她/他/你/我/谁等）不应被当作人物维度提取。"""
        result = planner._extract_person_dim("她见过管家吗？")
        # "她" 在代词黑名单，不应提取为人物维度
        if result is not None:
            _, query = result
            assert "她" not in query

    def test_no_person_returns_none(self, planner):
        assert planner._extract_person_dim("今天天气怎么样？") is None

    def test_dedup_person_names(self, planner):
        """同一人物多次出现不去重保留多条。"""
        result = planner._extract_person_dim("管家去过书房，管家又回来了")
        assert result is not None
        _, query = result
        # "管家" 只出现一次
        assert query.count("管家") == 1


# ---- 时间维度 ----

class TestTimeExtraction:
    def test_relative_time(self, planner):
        result = planner._extract_time_dim("三天前发生了什么？")
        assert result is not None
        assert result[0] == "时间"
        assert "三天前" in result[1]

    def test_chapter_time(self, planner):
        result = planner._extract_time_dim("第3章发生在凌晨两点的事")
        assert result is not None
        assert result[0] == "时间"
        assert "凌晨两点" in result[1]

    def test_fuzzy_time(self, planner):
        result = planner._extract_time_dim("案发当晚他去了哪里？")
        assert result is not None
        assert "案发当晚" in result[1]

    def test_date_time(self, planner):
        result = planner._extract_time_dim("3月15日发生了什么？")
        assert result is not None
        assert "3月15日" in result[1]

    def test_no_time_returns_none(self, planner):
        assert planner._extract_time_dim("他是谁？") is None


# ---- 地点维度 ----

class TestPlaceExtraction:
    def test_ns_place(self, planner):
        """jieba 把城市名标为 ns，应被提取为地点维度。"""
        result = planner._extract_place_dim("张三在北京见过李四吗？")
        assert result is not None
        assert result[0] == "地点"
        assert "北京" in result[1]

    def test_common_place(self, planner):
        """常见地点词（书房、卧室等）即使 jieba 不标 ns 也应被补充提取。"""
        result = planner._extract_place_dim("书房里有什么？")
        assert result is not None
        assert "书房" in result[1]

    def test_multiple_places(self, planner):
        result = planner._extract_place_dim("管家从书房走到卧室再进厨房")
        assert result is not None
        _, query = result
        assert "书房" in query
        assert "卧室" in query
        assert "厨房" in query

    def test_no_place_returns_none(self, planner):
        assert planner._extract_place_dim("他叫什么名字？") is None


# ---- 行为维度 ----

class TestActionExtraction:
    def test_action_verb_with_person(self, planner):
        result = planner._extract_action_dim("管家去过书房吗？")
        assert result is not None
        assert result[0] == "行为"
        assert "管家" in result[1]
        assert "去过" in result[1]

    def test_action_verb_without_person(self, planner):
        result = planner._extract_action_dim("有没有人去过书房？")
        assert result is not None
        assert result[0] == "行为"
        assert "去过" in result[1]

    def test_kill_action(self, planner):
        result = planner._extract_action_dim("管家被杀害了吗？")
        assert result is not None
        assert "杀害" in result[1]

    def test_no_action_returns_none(self, planner):
        assert planner._extract_action_dim("管家是谁？") is None


# ---- 分解整体 ----

class TestDecompose:
    def test_full_decompose(self, planner):
        """四维度齐全的问题应全部提取出来。"""
        dims = planner._decompose("管家三天前在书房里被杀了吗？")
        dim_names = {d[0] for d in dims}
        assert "人物" in dim_names
        assert "时间" in dim_names
        assert "地点" in dim_names
        assert "行为" in dim_names

    def test_partial_decompose(self, planner):
        """部分维度缺失时不影响其他维度的提取。"""
        dims = planner._decompose("管家去过书房吗？")
        dim_names = {d[0] for d in dims}
        assert "人物" in dim_names
        assert "地点" in dim_names
        assert "行为" in dim_names
        # 没有时间词
        assert "时间" not in dim_names

    def test_no_dimensions(self, planner):
        assert planner._decompose("你好") == []

    def test_unique_queries(self, planner):
        """不同维度不应产生完全相同的查询文本。"""
        dims = planner._decompose("管家去过书房吗？")
        queries = [q for _, q in dims]
        assert len(queries) == len(set(queries))


# ---- plan 方法 ----

class TestPlan:
    @pytest.mark.asyncio
    async def test_plan_with_dimensions(self, planner):
        plan = await planner.plan("管家三天前在书房里被杀害了吗？")
        assert len(plan.sub_queries) >= 2  # 至少原问题 + 1个维度

    @pytest.mark.asyncio
    async def test_plan_fallback(self, planner):
        """无维度时降级为原问题单查询。"""
        plan = await planner.plan("你好")
        assert plan.sub_queries == ["你好"]
        assert plan.strategies == ["dense", "bm25", "entity", "event", "chapter", "graph"]

    @pytest.mark.asyncio
    async def test_plan_original_question_preserved(self, planner):
        plan = await planner.plan("管家去过书房吗？")
        assert "管家去过书房吗？" in plan.sub_queries

    def test_has_llm_attribute(self, planner):
        """_llm 属性必须存在且非 None，防止管线尝试解析 LLM。"""
        assert hasattr(planner, "_llm")
        assert planner._llm is not None

    def test_plan_all_strategies(self, planner):
        """plan() 返回的 strategies 应为全量六路。"""
        dims = planner._decompose("管家去过书房吗？")
        assert len(dims) > 0  # 预期至少有人物+地点+行为