"""Small, local Chinese text embeddings. Loading never calls a network service."""

from __future__ import annotations

from hashlib import file_digest
from pathlib import Path

import numpy as np

MODEL_DIR = Path(__file__).resolve().parents[1] / "models" / "bge-small-zh-v1.5"
FILES = {
    "model_quantized.onnx": "15b717c382bcb518ba457b93ea6850ede7f4f1cd8937454aa06972366cd19bcc",
    "tokenizer.json": "48cea5d44424912a6fd1ea647bf4fe50b55ab8b1e5879c3275f80e339e8fae26",
}


def verify(directory: Path) -> None:
    for filename, expected in FILES.items():
        with (directory / filename).open("rb") as f:
            if file_digest(f, "sha256").hexdigest() != expected:
                raise ValueError(f"{filename} 校验失败，请重新获取模型。")


class LocalEncoder:
    name = "bge-small-zh-v1.5-onnx-q8-15b717c3"
    query_prefix = "为这个句子生成表示以用于检索相关文章："

    def __init__(self, directory: Path = MODEL_DIR):
        verify(directory)
        import onnxruntime as ort
        from tokenizers import Tokenizer

        ort.disable_telemetry_events()
        self.tok = Tokenizer.from_file(str(directory / "tokenizer.json"))
        self.tok.enable_truncation(max_length=512)
        self.tok.enable_padding(pad_id=0, pad_token="[PAD]")
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 2
        opts.inter_op_num_threads = 1
        opts.add_session_config_entry("session.intra_op.allow_spinning", "0")
        opts.add_session_config_entry("session.inter_op.allow_spinning", "0")
        self.model = ort.InferenceSession(
            str(directory / "model_quantized.onnx"), opts, providers=["CPUExecutionProvider"]
        )

    def encode(self, texts: list[str], query: bool = False) -> np.ndarray:
        vectors = []
        prefix = self.query_prefix if query else ""
        for i in range(0, len(texts), 8):
            batch = self.tok.encode_batch([prefix + t for t in texts[i : i + 8]])
            inputs = {
                "input_ids": np.asarray([t.ids for t in batch], dtype=np.int64),
                "attention_mask": np.asarray([t.attention_mask for t in batch], dtype=np.int64),
                "token_type_ids": np.asarray([t.type_ids for t in batch], dtype=np.int64),
            }
            vecs = self.model.run(["last_hidden_state"], inputs)[0][:, 0, :].astype(np.float32)
            vectors.append(vecs / np.maximum(np.linalg.norm(vecs, axis=1, keepdims=True), 1e-12))
        return np.concatenate(vectors) if vectors else np.empty((0, 512), np.float32)
