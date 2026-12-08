"""DetectiveQA 块化转换单测：段落合并与证据段落到块的映射。"""
from eval.detectiveqa import build_dataset, chunk_paragraphs


class TestChunkParagraphs:
    def test_merges_until_size_reached(self):
        paragraphs = [char * 100 for char in "abcde"]

        chunks, mapping = chunk_paragraphs(paragraphs, 250)

        # 段 1~3 累计 300 字达到阈值封块；段 4~5 作为收尾块。
        assert len(chunks) == 2
        assert chunks[0] == "\n".join(paragraphs[:3])
        assert chunks[1] == "\n".join(paragraphs[3:])
        assert mapping == {1: 0, 2: 0, 3: 0, 4: 1, 5: 1}

    def test_single_oversized_paragraph_becomes_own_chunk(self):
        chunks, mapping = chunk_paragraphs(["x" * 600, "y" * 10], 500)

        assert len(chunks) == 2
        assert mapping == {1: 0, 2: 1}

    def test_no_chunk_when_disabled_caller(self):
        # chunk_chars<=0 时由 build_dataset 走段落级分支，这里只验证函数本身
        # 在阈值大于总字数时退化为单块。
        chunks, mapping = chunk_paragraphs(["a", "b"], 10_000)

        assert chunks == ["a\nb"]
        assert mapping == {1: 0, 2: 0}


class TestBuildDatasetChunked:
    def _annotation(self):
        return {
            "questions": [
                {
                    "question": "谁说了谎？",
                    "options": {"A": "甲", "B": "乙"},
                    "answer": "A",
                    "clue_position": [2, -1],
                    "answer_position": 5,
                }
            ]
        }

    def test_qrels_mapped_to_chunk_ids(self):
        paragraphs = [char * 100 for char in "abcde"]

        dataset = build_dataset(
            7, "zh", paragraphs, self._annotation(), mode="retrieval", chunk_chars=250
        )

        assert [doc.id for doc in dataset.corpus] == ["7-c1", "7-c2"]
        query = dataset.queries[0]
        # 证据段 2 属于块 1，答案段 5 属于块 2；-1 推理步被忽略。
        assert set(query.relevant) == {"7-c1", "7-c2"}

    def test_paragraph_mode_unchanged(self):
        paragraphs = [char * 100 for char in "abcde"]

        dataset = build_dataset(
            7, "zh", paragraphs, self._annotation(), mode="retrieval"
        )

        assert [doc.id for doc in dataset.corpus] == [f"7-p{i}" for i in range(1, 6)]
        assert set(dataset.queries[0].relevant) == {"7-p2", "7-p5"}
