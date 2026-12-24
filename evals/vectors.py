"""向量检索、混合检索和重排的对比实验。只用来评测，不随 MAD 安装。

准备（模型都是 MIT 许可）：
  pip install numpy onnxruntime "tokenizers<1"
  从 huggingface.co/Xenova/bge-small-zh-v1.5 下载 tokenizer.json、onnx/model.onnx 到 <目录>/bge/
  从 huggingface.co/Xenova/bge-reranker-base 下载 tokenizer.json、onnx/model_quantized.onnx（改名 model.onnx）到 <目录>/rr/
运行：python evals/vectors.py <目录> [--test]
"""

from pathlib import Path
import sys
import time

import numpy as np
import onnxruntime
from tokenizers import Tokenizer

import run
from run import kb, questions

# bge 的作者要求给“问题”加上这句话，文档不加。
QUERY = "为这个句子生成表示以用于检索相关文章："


class Model:
    def __init__(self, folder, limit=512):
        self.tokenizer = Tokenizer.from_file(str(folder / "tokenizer.json"))
        self.tokenizer.enable_truncation(limit)
        self.tokenizer.enable_padding()
        self.session = onnxruntime.InferenceSession(str(folder / "model.onnx"), providers=["CPUExecutionProvider"])
        self.names = {i.name for i in self.session.get_inputs()}

    def __call__(self, batch):
        coded = self.tokenizer.encode_batch(batch)
        feed = {"input_ids": [c.ids for c in coded], "attention_mask": [c.attention_mask for c in coded],
                "token_type_ids": [c.type_ids for c in coded]}
        return self.session.run(None, {k: np.array(v, dtype=np.int64) for k, v in feed.items() if k in self.names})[0]


def embed(model, texts):
    """每段文字 → 512 个数。取第一个位置（[CLS]）的输出，再把长度缩放成 1，点积就是余弦相似度。"""
    rows = [model(texts[i:i + 16])[:, 0] for i in range(0, len(texts), 16)]
    out = np.concatenate(rows)
    return out / np.linalg.norm(out, axis=1, keepdims=True)


def full(chunk):
    return chunk.title + "\n" + chunk.text


def fuse(*rankings, k=60):
    """RRF：每个排名里第 r 名得 1/(k+r) 分，加起来重新排。只看名次，不用管两种分数怎么换算。"""
    total = {}
    for ranking in rankings:
        for r, item in enumerate(ranking, 1):
            total[item] = total.get(item, 0) + 1 / (k + r)
    return sorted(total, key=lambda item: -total[item])


def main():
    folder = Path(sys.argv[1])
    sets = [questions.DEV] + ([questions.TEST] if "--test" in sys.argv else [])
    unknown = [questions.UNKNOWN_DEV] + ([questions.UNKNOWN_TEST] if "--test" in sys.argv else [])
    chunks = kb.load(run.ROOT)
    index = kb.Index(chunks)
    bge, reranker = Model(folder / "bge"), Model(folder / "rr")
    matrix = embed(bge, [full(c) for c in chunks])
    asked = [q for cases in sets for q, _ in cases] + [q for group in unknown for q in group]
    started = time.time()
    vectors = dict(zip(asked, embed(bge, [QUERY + q for q in asked])))
    print(f"向量：{len(chunks)} 段 × {matrix.shape[1]} 维；每个问题 {(time.time() - started) / len(asked) * 1000:.0f} 毫秒")

    def keyword(q, k=20):
        return [c for c, _ in index.search(q, k)]

    def vector(q, k=20):
        return [chunks[i] for i in np.argsort(-(matrix @ vectors[q]))[:k]]

    def hybrid(q):
        return fuse(keyword(q), vector(q))

    ranked = {}

    def rerank(q):
        """把混合检索的前 10 段和问题逐对交给重排模型打分。"""
        if q not in ranked:
            top = hybrid(q)[:10]
            pairs = [(q, full(c)) for c in top]
            points = np.concatenate([reranker(pairs[i:i + 5])[:, 0] for i in range(0, len(pairs), 5)])
            ranked[q] = [(top[i], float(points[i])) for i in np.argsort(-points)]
        return [c for c, _ in ranked[q]]

    print(f"{'':20}" + "".join(f" | {name} 命中@1 @3  MRR" for name in ("DEV", "TEST")[:len(sets)]))
    for name, search in (("关键词（MAD 用的）", keyword), ("向量", vector), ("混合（RRF）", hybrid), ("混合 + 重排", rerank)):
        run.show(name, search, sets)

    started = time.time()
    rerank("模拟器连不上怎么办") if "模拟器连不上怎么办" in vectors else rerank(asked[0])
    print("\n能不能分清“有答案”和“没答案”（AUC，0.5 是瞎猜，1 是全分清）")
    tops = {"关键词覆盖率": lambda q: (index.search(q, 1) or [(None, 0)])[0][1],
            "向量相似度": lambda q: float((matrix @ vectors[q]).max()),
            "重排分数": lambda q: (rerank(q), ranked[q][0][1])[1]}
    for name, top in tops.items():
        row = f"{name:14}"
        for cases, group in zip(sets, unknown):
            yes, no = [top(q) for q, _ in cases], [top(q) for q in group]
            row += f" | {np.mean([(a > b) + (a == b) / 2 for a in yes for b in no]):.2f}"
        print(row)


if __name__ == "__main__":
    main()
