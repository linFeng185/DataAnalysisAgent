"""ONNX Runtime 嵌入后端测试，覆盖 spec/46 与 7.7.4（编码分块与串行）。

事实依据：pytest 经 tests/conftest.py 与 tests/test_memory/__init__.py 收集；
tests/test_memory/ 既有文件覆盖 long_term_store / vector_store_milvus 等主题，
无嵌入后端主题；本文件只做 numpy 数学断言与路径解析断言，不读写数据文件，
不加载真实大模型（真实模型一致性由本地模型可用时另行验证）；编码分块与串行用
onnxruntime / tokenizers 替身验证。
"""

from __future__ import annotations

import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from src.memory import embedding_backend  # noqa: E402
from src.memory.embedding_backend import (  # noqa: E402
    mean_pool_normalize,
    resolve_model_files,
)


class TestMeanPoolNormalize:
    """验证池化与归一化的数学行为。"""

    # 方法作用：验证池化只对未被 mask 的位置求平均。
    # Args: self - 测试实例。
    # Returns: 无返回值，断言失败时由 pytest 报告。
    def test_pooling_ignores_masked_positions(self) -> None:
        """padding 位置必须被排除，否则短句向量会被拉偏。"""
        # Arrange
        hidden = np.array([[[1.0, 1.0], [3.0, 3.0], [99.0, 99.0]]], dtype=np.float32)
        mask = np.array([[1, 1, 0]], dtype=np.int64)

        # Act
        result = mean_pool_normalize(hidden, mask)

        # Assert
        expected = np.array([2.0, 2.0]) / np.linalg.norm([2.0, 2.0])
        assert np.allclose(result[0], expected, atol=1e-6)

    # 方法作用：验证输出已做 L2 归一化。
    # Args: self - 测试实例。
    # Returns: 无返回值，断言失败时由 pytest 报告。
    def test_output_is_l2_normalized(self) -> None:
        """归一化后模长必须为 1，否则余弦检索会失真。"""
        # Arrange
        hidden = np.random.default_rng(0).random((3, 5, 8)).astype(np.float32)
        mask = np.ones((3, 5), dtype=np.int64)

        # Act
        result = mean_pool_normalize(hidden, mask)

        # Assert
        norms = np.linalg.norm(result, axis=1)
        assert np.allclose(norms, 1.0, atol=1e-5)

    # 方法作用：验证 padding 长度不影响结果。
    # Args: self - 测试实例。
    # Returns: 无返回值，断言失败时由 pytest 报告。
    def test_padding_length_does_not_change_result(self) -> None:
        """同一条文本在不同 batch 里长度不同，向量必须一致。"""
        # Arrange
        core = np.array([[1.0, 2.0, 3.0], [4.0, 5.0, 6.0]], dtype=np.float32)
        short_hidden = core[None, :, :]
        short_mask = np.array([[1, 1]], dtype=np.int64)
        long_hidden = np.concatenate(
            [core, np.zeros((2, 3), dtype=np.float32)], axis=0)[None, :, :]
        long_mask = np.array([[1, 1, 0, 0]], dtype=np.int64)

        # Act
        short_result = mean_pool_normalize(short_hidden, short_mask)
        long_result = mean_pool_normalize(long_hidden, long_mask)

        # Assert
        assert np.allclose(short_result, long_result, atol=1e-6)

    # 方法作用：验证全零 mask 不产生除零异常。
    # Args: self - 测试实例。
    # Returns: 无返回值，断言失败时由 pytest 报告。
    def test_all_zero_mask_is_safe(self) -> None:
        """脏输入不得让检索链路崩溃。"""
        # Arrange
        hidden = np.zeros((1, 3, 4), dtype=np.float32)
        mask = np.zeros((1, 3), dtype=np.int64)

        # Act
        result = mean_pool_normalize(hidden, mask)

        # Assert
        assert result.shape == (1, 4)
        assert np.all(np.isfinite(result))

    # 方法作用：验证输出形状与 dtype 契约。
    # Args: self - 测试实例。
    # Returns: 无返回值，断言失败时由 pytest 报告。
    def test_output_contract(self) -> None:
        """编码结果形状与 dtype 必须供 VectorEntry 直接消费。"""
        # Arrange
        hidden = np.random.default_rng(1).random((2, 4, 6)).astype(np.float32)
        mask = np.ones((2, 4), dtype=np.int64)

        # Act
        result = mean_pool_normalize(hidden, mask)

        # Assert
        assert isinstance(result, np.ndarray)
        assert result.shape == (2, 6)
        assert result.dtype == np.float32


class TestResolveModelFiles:
    """验证模型文件定位与错误提示。"""

    # 方法作用：验证完整目录能解析出两个必需文件。
    # Args: self - 测试实例；tmp_path - pytest 临时目录。
    # Returns: 无返回值，断言失败时由 pytest 报告。
    def test_resolves_onnx_and_tokenizer(self, tmp_path: Path) -> None:
        """标准 sentence-transformers 目录结构必须被识别。"""
        # Arrange
        (tmp_path / "onnx").mkdir()
        (tmp_path / "onnx" / "model.onnx").write_bytes(b"stub")
        (tmp_path / "tokenizer.json").write_text("{}", encoding="utf-8")

        # Act
        onnx_path, tokenizer_path = resolve_model_files(str(tmp_path))

        # Assert
        assert onnx_path.endswith("model.onnx")
        assert tokenizer_path.endswith("tokenizer.json")

    # 方法作用：验证 ONNX 文件缺失时给出可操作的错误。
    # Args: self - 测试实例；tmp_path - pytest 临时目录。
    # Returns: 无返回值，断言失败时由 pytest 报告。
    def test_missing_onnx_raises_actionable_error(self, tmp_path: Path) -> None:
        """缺失必须显式失败并指出期望路径，不能静默回退。"""
        # Act / Assert
        with pytest.raises(FileNotFoundError) as caught:
            resolve_model_files(str(tmp_path))
        assert "onnx" in str(caught.value).lower()

    # 方法作用：验证 tokenizer 缺失时同样报错。
    # Args: self - 测试实例；tmp_path - pytest 临时目录。
    # Returns: 无返回值，断言失败时由 pytest 报告。
    def test_missing_tokenizer_raises(self, tmp_path: Path) -> None:
        """缺少分词器无法编码，必须失败关闭。"""
        # Arrange
        (tmp_path / "onnx").mkdir()
        (tmp_path / "onnx" / "model.onnx").write_bytes(b"stub")

        # Act / Assert
        with pytest.raises(FileNotFoundError) as caught:
            resolve_model_files(str(tmp_path))
        assert "tokenizer" in str(caught.value).lower()


class _FakeTokenizer:
    """分词器替身：文本 t<序号> 编成 序号+1 的 token 重复 (序号 % 5 + 1) 次，补齐到本批最长。"""

    # 方法作用：记录补齐与截断配置（替身不使用）。
    # Args: kwargs - 配置。
    # Returns: 无返回值。
    def enable_padding(self, **kwargs: Any) -> None:
        self.padding = kwargs

    # 方法作用：记录截断配置（替身不使用）。
    # Args: kwargs - 配置。
    # Returns: 无返回值。
    def enable_truncation(self, **kwargs: Any) -> None:
        self.truncation = kwargs

    # 方法作用：批量分词并补齐到本批最长。
    # Args: texts - 文本列表。
    # Returns: 带 ids / attention_mask / type_ids 的编码列表。
    def encode_batch(self, texts: list[str]) -> list[SimpleNamespace]:
        rows = [[int(text[1:]) + 1] * (int(text[1:]) % 5 + 1) for text in texts]
        width = max(len(row) for row in rows)
        return [SimpleNamespace(ids=row + [0] * (width - len(row)),
                                attention_mask=[1] * len(row) + [0] * (width - len(row)),
                                type_ids=[0] * width) for row in rows]


class _FakeSession:
    """ONNX 会话替身：隐状态 [token, 1]；记录每次前向的批大小与同时在跑的前向数。"""

    # 方法作用：初始化计数。
    # Args: delay - 每次前向的耗时（秒）。
    # Returns: 无返回值。
    def __init__(self, delay: float = 0.0) -> None:
        self.delay, self.batches, self.active, self.max_active = delay, [], 0, 0
        self.lock = threading.Lock()

    # 方法作用：返回图输入定义。
    # Args: 无。
    # Returns: 输入名列表。
    def get_inputs(self) -> list[SimpleNamespace]:
        return [SimpleNamespace(name=name) for name in ("input_ids", "attention_mask", "token_type_ids")]

    # 方法作用：模拟一次前向。
    # Args: _outputs - 输出名；feed - 输入张量。
    # Returns: [(batch, seq, 2) 隐状态]。
    def run(self, _outputs: Any, feed: dict[str, np.ndarray]) -> list[np.ndarray]:
        with self.lock:
            self.active += 1
            self.max_active = max(self.max_active, self.active)
            self.batches.append(int(feed["input_ids"].shape[0]))
        try:
            time.sleep(self.delay)
            ids = feed["input_ids"].astype(np.float32)
            return [np.stack([ids, np.ones_like(ids)], axis=-1)]
        finally:
            with self.lock:
                self.active -= 1


# 方法作用：用替身 onnxruntime / tokenizers 加载编码函数。
# Args: monkeypatch - 补丁工具；tmp_path - 模型目录；delay - 每次前向耗时。
# Returns: (编码函数, 会话替身)。
def _load_fake(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, delay: float = 0.0) -> tuple[Any, _FakeSession]:
    (tmp_path / "onnx").mkdir()
    (tmp_path / "onnx" / "model.onnx").write_bytes(b"stub")
    (tmp_path / "tokenizer.json").write_text("{}", encoding="utf-8")
    session = _FakeSession(delay)
    ort = SimpleNamespace(SessionOptions=SimpleNamespace,
                          GraphOptimizationLevel=SimpleNamespace(ORT_ENABLE_ALL="all"),
                          InferenceSession=lambda *args, **kwargs: session)
    tokenizers = SimpleNamespace(Tokenizer=SimpleNamespace(from_file=lambda _path: _FakeTokenizer()))
    monkeypatch.setitem(sys.modules, "onnxruntime", ort)
    monkeypatch.setitem(sys.modules, "tokenizers", tokenizers)
    return embedding_backend.load_embed_fn(str(tmp_path)), session


class TestEncodeBatching:
    """覆盖 7.7.4：大批文本按块前向（内存只随块大小增长），同一进程同一时刻只跑一次前向，输出与输入一一对应。"""

    # 方法作用：验证大批文本拆成不超过块大小的多次前向，结果顺序与输入一致。
    # Args: self - 测试实例；monkeypatch - 补丁工具；tmp_path - 临时目录。
    # Returns: 无返回值，断言失败时由 pytest 报告。
    def test_large_batch_runs_in_bounded_chunks_in_order(self, monkeypatch: pytest.MonkeyPatch,
                                                         tmp_path: Path) -> None:
        """69 条按 32 条一块前向 3 次；第 i 条向量的两个分量之比恰为 i+1（未错位、未混入补齐位）。"""
        # Arrange
        encode, session = _load_fake(monkeypatch, tmp_path)
        texts = [f"t{i}" for i in range(69)]
        size = embedding_backend.ENCODE_BATCH_SIZE

        # Act
        vectors = encode(texts)

        # Assert
        assert size == 32
        assert session.batches == [32, 32, 5]
        assert len(vectors) == 69
        for index, vector in enumerate(vectors):
            assert vector[0] / vector[1] == pytest.approx(index + 1, rel=1e-5)

    # 方法作用：验证多个线程同时编码时前向串行。
    # Args: self - 测试实例；monkeypatch - 补丁工具；tmp_path - 临时目录。
    # Returns: 无返回值，断言失败时由 pytest 报告。
    def test_concurrent_encodes_run_one_forward_at_a_time(self, monkeypatch: pytest.MonkeyPatch,
                                                          tmp_path: Path) -> None:
        """4 个线程各编码 70 条：前向总数 12 次，任一时刻最多 1 次在跑，峰值内存只有一块的量。"""
        # Arrange
        encode, session = _load_fake(monkeypatch, tmp_path, delay=0.01)
        results: list[int] = []
        threads = [threading.Thread(target=lambda: results.append(len(encode([f"t{i}" for i in range(70)]))))
                   for _ in range(4)]

        # Act
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)

        # Assert
        assert results == [70, 70, 70, 70]
        assert len(session.batches) == 12
        assert session.max_active == 1

    # 方法作用：验证空输入不前向。
    # Args: self - 测试实例；monkeypatch - 补丁工具；tmp_path - 临时目录。
    # Returns: 无返回值，断言失败时由 pytest 报告。
    def test_empty_input_skips_forward(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        """空列表直接返回空列表，不调用会话。"""
        # Arrange
        encode, session = _load_fake(monkeypatch, tmp_path)

        # Act
        vectors = encode([])

        # Assert
        assert vectors == []
        assert session.batches == []
