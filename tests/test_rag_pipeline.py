"""RAG 工业级管线回归测试（tests/test_rag_pipeline.py）.

覆盖：ingest 幂等（md/docx/html/pdf）、QC 门禁拒绝/放行、切分行号与重叠、
pgvector 幂等写入、维度/模型不匹配报错、检索确定性、黄金集达标（recall@10/faithfulness）。
DB 相关测试在 pgvector 不可用时自动 skip；黄金集测试依赖先跑过
`python -m core.rag_pipeline index`（否则 skip 并提示）。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from core.rag_pipeline import (  # noqa: E402
    SlidingWindowChunker, SemanticChunker, split_oversized, run_qc,
    PgVectorStore, persist_tokens, load_tokens,
    Embedder, Reranker, HybridRetriever, load_golden, Chunk,
)
from core.rag_pipeline.ingest import ingest_file, ingest_paths  # noqa: E402
from core.rag_pipeline import MAX_CHUNK_CHARS  # noqa: E402

TEST_TABLE = "rag_chunks_test"


# ---------- fixtures ----------
@pytest.fixture(scope="module")
def embedder():
    try:
        emb = Embedder()
        emb.dim  # 触发加载
    except Exception as e:  # noqa: BLE001
        pytest.skip(f"embedding 模型不可用: {e}")
    return emb


@pytest.fixture(scope="module")
def test_store():
    try:
        store = PgVectorStore(table=TEST_TABLE)
    except Exception as e:  # noqa: BLE001
        pytest.skip(f"pgvector 不可用: {e}")
    store.conn.execute(f"DROP TABLE IF EXISTS {TEST_TABLE}")
    store.ensure_table()
    yield store
    store.conn.execute(f"DROP TABLE IF EXISTS {TEST_TABLE}")
    store.close()


@pytest.fixture(scope="module")
def prod_retriever(embedder):
    """生产库检索器（依赖先跑过 index）。"""
    tokens_path = ROOT / ".ragcache" / "rag_bm25_tokens.json"
    try:
        store = PgVectorStore(table="rag_chunks")
    except Exception as e:  # noqa: BLE001
        pytest.skip(f"pgvector 不可用: {e}")
    if store.count() == 0 or not tokens_path.exists():
        store.close()
        pytest.skip("生产索引为空：先运行 `python -m core.rag_pipeline index`")
    rows = load_tokens(tokens_path)
    store.close()
    prod = PgVectorStore(table="rag_chunks")
    retriever = HybridRetriever(prod, embedder, Reranker(), bm25_rows=rows)
    yield retriever
    prod.close()


# ---------- ingest 幂等 ----------
def _write(tmp_path: Path, name: str, content: str) -> Path:
    p = tmp_path / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8")
    return p


CORPUS_TEXT = "# 测试规范\n\n- 第一条规则：narration 每句不超过 28 个字。\n- 第二条规则：字幕每句不超过 12 个字。\n\n## 小节\n\nBGM 标准音量 0.04，旁白密集时降到 0.02。"


def test_ingest_idempotent_same_sha(tmp_path):
    f = _write(tmp_path, "a/spec.md", CORPUS_TEXT)
    d1 = ingest_file(f, root=tmp_path)
    d2 = ingest_file(f, root=tmp_path)
    assert d1.doc_id == d2.doc_id and d1.sha256 == d2.sha256
    assert d1.text_md == d2.text_md
    # 内容逐字节一致 → sha 一致；换行/空行规范化不影响幂等
    f2 = _write(tmp_path, "a/spec2.md", CORPUS_TEXT.replace("\n\n", "\n\n\n") + "\n")
    d3 = ingest_file(f2, root=tmp_path)
    assert d3.sha256 == d1.sha256  # 规范化后相同内容 sha 一致


def test_ingest_docx_html(tmp_path):
    import docx  # python-docx
    doc = docx.Document()
    doc.add_heading("音频规范", level=1)
    doc.add_paragraph("BGM 标准音量 0.04。")
    docx_path = tmp_path / "audio.docx"
    doc.save(str(docx_path))
    d = ingest_file(docx_path, root=tmp_path)
    assert d.fmt == "docx" and "0.04" in d.text_md and "音频规范" in d.text_md

    html = _write(tmp_path, "page.html",
                  "<html><head><script>var x=1;</script></head><body><article>"
                  "<h1>字幕规范</h1><p>字幕每句不超过 12 个字。</p></article></body></html>")
    d2 = ingest_file(html, root=tmp_path)
    assert d2.fmt == "html" and "12 个字" in d2.text_md and "var x=1" not in d2.text_md


def test_ingest_pdf(tmp_path):
    pdf_path = tmp_path / "spec.pdf"
    _make_pdf(pdf_path, "BGM volume is 0.04 for normal scenes.")
    d = ingest_file(pdf_path, root=tmp_path)
    assert d.fmt == "pdf"
    assert "0.04" in d.text_md


def _make_pdf(path: Path, text: str) -> None:
    """手工构造最小合法 PDF（含正确 xref），供 pypdf 提取文本。"""
    objs = []
    objs.append(b"<</Type/Catalog/Pages 2 0 R>>")
    objs.append(b"<</Type/Pages/Kids[3 0 R]/Count 1>>")
    objs.append(b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]/Contents 4 0 R/"
                b"Resources<</Font<</F1 5 0 R>>>>>>")
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode("latin-1")
    objs.append(b"<</Length " + str(len(stream)).encode() + b">>stream\n" + stream + b"\nendstream")
    objs.append(b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>")
    out = b"%PDF-1.4\n"
    offsets = []
    for i, body in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + body + b"\nendobj\n"
    xref_at = len(out)
    out += b"xref\n0 " + str(len(objs) + 1).encode() + b"\n"
    out += b"0000000000 65535 f \n"
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += (b"trailer<</Size " + str(len(objs) + 1).encode() + b"/Root 1 0 R>>\n"
            b"startxref\n" + str(xref_at).encode() + b"\n%%EOF")
    path.write_bytes(out)


# ---------- chunking ----------
def test_chunk_records_fields_and_lines(tmp_path):
    f = _write(tmp_path, "doc.md", CORPUS_TEXT)
    text = f.read_text(encoding="utf-8")
    chunks = SlidingWindowChunker().chunk("doc", text)
    assert chunks
    for i, c in enumerate(chunks):
        assert c.ord == i and c.doc_id == "doc"
        assert c.n_chars == len(c.text)
        assert 1 <= c.start_line <= c.end_line <= len(text.split("\n"))
        assert c.n_sentences >= 1


def test_chunk_window_and_overlap():
    # 无段落边界的长文本 → 滑窗按 window_chars 聚合，相邻块有重叠
    text = "".join(f"这是第{i}句测试内容，用于验证滑窗聚合行为。" for i in range(60))
    chunks = SlidingWindowChunker(window_chars=380, overlap_chars=80).chunk("t", text)
    assert len(chunks) >= 3
    assert all(c.n_chars <= MAX_CHUNK_CHARS for c in chunks)
    overlapped = sum(1 for a, b in zip(chunks, chunks[1:]) if _shared(a.text, b.text))
    assert overlapped >= 1


def _shared(a: str, b: str) -> bool:
    for n in (12, 10, 8):
        for i in range(0, max(1, len(a) - n)):
            if a[i:i + n] in b:
                return True
    return False


def test_semantic_chunker_breaks_on_topic_shift(embedder):
    text = ("夏天祭典的灯笼在河边排列。\n\n"
            "数据库使用 pgvector 存储 embedding 向量。\n\n"
            "烟花在海面炸开，映亮了她的笑脸。\n\n"
            "IVFFlat 索引需要配置 lists 参数。")
    chunks = SemanticChunker(embedder.embed).chunk("t", text)
    assert len(chunks) >= 2  # 语义断点把技术句与剧情句分开
    assert run_qc(chunks).verdict == "PASS"


def test_renumber_after_oversize_split():
    long_text = "这是一段超长的剧情描述。" * 60  # ~660 字
    chunks = [Chunk("d", 0, long_text, len(long_text), 60, 1, 1),
              Chunk("d", 1, "正常内容块，包含有效信息。", 14, 1, 2, 2)]
    out, split_src = split_oversized(chunks)
    assert len(split_src) == 1 and out[0].n_chars <= MAX_CHUNK_CHARS
    assert [c.ord for c in out] == list(range(len(out)))


# ---------- QC 门禁 ----------
def test_qc_rejects_trivial_corpus():
    chunks = [Chunk("d", 0, "碎" * 12, 12, 1, 1, 1) for _ in range(7)]  # 全是琐碎块
    chunks.append(Chunk("d", 7, "正常" * 200, 400, 10, 2, 2))
    report = run_qc(chunks)
    assert report.verdict == "FAIL" and report.trivial_rate > 0.15
    assert report.trivial and "thin" in report.trivial[0]["reasons"][0]


def test_qc_splits_oversize_then_passes():
    # 有差异的长文本（完全重复会触发 dup 检测——那是门禁的正确行为，另测）
    long_text = "".join(
        f"质量门禁规则{i}：抽帧检查点{i}需覆盖首帧中点帧与高潮帧。" for i in range(30))
    chunks = [Chunk("d", 0, long_text, len(long_text), 30, 1, 1)]
    out, split_src = split_oversized(chunks)
    report = run_qc(out)
    assert split_src and report.verdict == "PASS" and report.trivial_rate == 0.0
    assert all(c.n_chars <= MAX_CHUNK_CHARS for c in out)


def test_qc_flags_duplicate_neighbors():
    # 相邻 chunk 几乎完全重复 → 琐碎（dup）计数 > 0
    same = "完全相同的重复内容块，用于验证相邻去重检测逻辑是否生效。" * 3
    chunks = [Chunk("d", 0, same, len(same), 3, 1, 1),
              Chunk("d", 1, same, len(same), 3, 2, 2)]
    report = run_qc(chunks)
    assert any("dup" in t["reasons"][0] for t in report.trivial)


def test_qc_pass_on_real_corpus(tmp_path):
    real = ROOT / "docs" / "rag_corpus" / "01-script-structure.md"
    if not real.exists():
        pytest.skip("语料不存在")
    chunks = SlidingWindowChunker().chunk("real", real.read_text(encoding="utf-8"))
    report = run_qc(chunks)
    assert report.verdict == "PASS"


# ---------- store / pgvector ----------
def _rows_for(doc_id: str, n: int = 3) -> list[dict]:
    return [{"doc_id": doc_id, "sha": "s1", "ord": i, "text": f"文档{doc_id}的第{i}块内容，BGM 音量 0.04。",
             "n_chars": 20} for i in range(n)]


def test_store_upsert_idempotent(test_store, embedder):
    rows = _rows_for("it-doc")
    vecs = [embedder.embed_one(r["text"]) for r in rows]
    n1 = test_store.upsert_chunks(rows, vecs)
    n2 = test_store.upsert_chunks(rows, vecs)  # 同 (doc_id, ord) 再写 → 更新而非新增
    assert n1 == n2 == len(rows)
    assert test_store.count() == len(rows)
    assert test_store.sha_index()["it-doc"] == "s1"
    hits = test_store.search_vector(vecs[0], k=5)
    assert hits and hits[0]["doc_id"] == "it-doc"


def test_store_dimension_mismatch(test_store, embedder):
    rows = _rows_for("dim-doc", 1)
    bad = [[0.0] * 64]  # 64 维 ≠ 384
    with pytest.raises(Exception) as ei:
        test_store.upsert_chunks(rows, bad)
    assert "维度" in str(ei.value)


def test_store_model_mismatch(test_store, embedder):
    rows = _rows_for("mm-doc", 1)
    test_store.upsert_chunks(rows, [embedder.embed_one(rows[0]["text"])])
    other = PgVectorStore(table=TEST_TABLE, model="other-model/v1")
    try:
        with pytest.raises(Exception) as ei:
            other.search_vector([0.0] * 384, k=3)
        assert "不匹配" in str(ei.value)
    finally:
        other.close()


def test_bm25_tokens_roundtrip(tmp_path):
    rows = [{"doc_id": "d", "ord": 0, "tokens": ["剧本", "结构", "规范"]}]
    p = tmp_path / "tokens.json"
    assert persist_tokens(p, rows) == 1
    assert load_tokens(p)[0]["tokens"] == ["剧本", "结构", "规范"]


# ---------- 检索确定性 ----------
def test_retrieval_deterministic(prod_retriever):
    q = "夏铃的角色设定是什么"
    r1 = prod_retriever.retrieve(q, top_k=10, mode="hybrid_rrf_rerank")
    r2 = prod_retriever.retrieve(q, top_k=10, mode="hybrid_rrf_rerank")
    k1 = [(h["doc_id"], h["ord"], h.get("rerank_score", h.get("rrf"))) for h in r1.hits]
    k2 = [(h["doc_id"], h["ord"], h.get("rerank_score", h.get("rrf"))) for h in r2.hits]
    assert k1 == k2
    assert k1 and k1[0][0] == "rag_corpus__04-character-design"


# ---------- 黄金集达标 ----------
def test_golden_metrics_meet_targets(prod_retriever, embedder):
    from core.rag_pipeline.evaluate import evaluate_pipeline
    cases = load_golden(ROOT / "datasets" / "rag_golden")
    assert len(cases) >= 20
    block = evaluate_pipeline(prod_retriever, cases, mode="hybrid_rrf_rerank", embedder=embedder)
    m = block["metrics"]
    assert m["recall@10"] >= 0.8, f"recall@10={m['recall@10']} 未达标"
    assert m["faithfulness"] >= 0.85, f"faithfulness={m['faithfulness']} 未达标"
