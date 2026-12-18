"""向量编码（bge-small-en-v1.5，CLS pooling + L2 归一化）。

为什么不用 sentence-transformers：环境里只有 transformers + torch，
bge 的用法就两行（CLS + normalize），自己写反而少一个依赖、也便于控制 batch 与线程。
"""
from __future__ import annotations

import os
import threading
from pathlib import Path

import numpy as np

MODEL_DIR = Path(os.getenv("ST_EMBED_DIR") or Path(__file__).resolve().parents[1] / "data" / "models" / "bge-small-en")
_LOCK = threading.Lock()
_STATE: dict = {}


def _load():
    with _LOCK:
        if _STATE:
            return _STATE["tok"], _STATE["model"]
        if (MODEL_DIR / "model.onnx").is_file():
            from tokenizers import Tokenizer
            import onnxruntime as ort
            options = ort.SessionOptions()
            options.intra_op_num_threads = 3
            options.inter_op_num_threads = 1
            session = ort.InferenceSession(str(MODEL_DIR / "model.onnx"), options, providers=["CPUExecutionProvider"])
            tok = Tokenizer.from_file(str(MODEL_DIR / "tokenizer.json"))
            tok.enable_padding()
            tok.enable_truncation(max_length=256)
            _STATE.update(tok=tok, model=session)
            return tok, session
        if not (MODEL_DIR / "config.json").is_file():
            raise FileNotFoundError("缺少本地 BGE 编码模型")
        import torch
        from transformers import AutoModel, AutoTokenizer

        torch.set_num_threads(4)
        tok = AutoTokenizer.from_pretrained(str(MODEL_DIR))
        model = AutoModel.from_pretrained(str(MODEL_DIR)).eval()
        _STATE.update(tok=tok, model=model)
        return tok, model

# 批量转向量
def encode(texts: list[str], batch_size: int = 64, max_length: int = 256) -> np.ndarray:
    """返回 L2 归一化后的 float32 矩阵 (n, 384)。"""
    tok, model = _load()
    if hasattr(model, "get_inputs"):
        batches = []
        for i in range(0, len(texts), batch_size):
            rows = tok.encode_batch(texts[i:i + batch_size])
            values = {"input_ids": "ids", "token_type_ids": "type_ids", "attention_mask": "attention_mask"}
            feed = {f.name: np.asarray([getattr(row, values[f.name]) for row in rows], dtype=np.int64)
                    for f in model.get_inputs()}
            hidden = model.run(None, feed)[0][:, 0, :]
            batches.append(hidden / np.maximum(np.linalg.norm(hidden, axis=1, keepdims=True), 1e-9))
        return np.vstack(batches).astype(np.float32) if batches else np.zeros((0, 384), dtype=np.float32)
    import torch
    out: list[np.ndarray] = []
    with torch.no_grad():
        for i in range(0, len(texts), batch_size):
            batch = texts[i:i + batch_size]
            enc = tok(batch, padding=True, truncation=True,
                      max_length=max_length, return_tensors="pt")
            hidden = model(**enc).last_hidden_state[:, 0]      # CLS
            hidden = torch.nn.functional.normalize(hidden, p=2, dim=1)
            out.append(hidden.cpu().numpy().astype(np.float32))
    if not out:
        return np.zeros((0, 384), dtype=np.float32)
    return np.vstack(out)

# 编码单条文字
def encode_one(text: str) -> np.ndarray:
    return encode([text])[0]

# 向量转成float32 再转成二进制
def to_blob(vec: np.ndarray) -> bytes:
    return np.asarray(vec, dtype=np.float32).tobytes()

# 把二进制数据重新解释成 float32 数组。
def from_blob(blob: bytes) -> np.ndarray:
    return np.frombuffer(blob, dtype=np.float32)
