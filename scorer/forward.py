import os


class ContextTooLong(Exception):
    pass


class ForwardResult:
    def __init__(self, token_count, raw):
        self.token_count = token_count
        self.raw = raw


class LlamaForward:
    def __init__(self, model_path):
        from llama_cpp import Llama

        self.model_path = model_path
        self.model_name = os.path.basename(model_path)
        self.llm = Llama(model_path=model_path, logits_all=True, verbose=False)
        n_ctx = getattr(self.llm, "n_ctx", None)
        self.n_ctx = n_ctx() if callable(n_ctx) else int(n_ctx or 0)

    def run(self, text):
        from scorer.curvature import curvature

        tokens = self.llm.tokenize(text.encode("utf-8"), add_bos=True)
        if self.n_ctx and len(tokens) > self.n_ctx:
            raise ContextTooLong()
        self.llm.reset()
        self.llm.eval(tokens)
        scores = self.llm.scores
        rows = []
        for index in range(len(tokens) - 1):
            row = scores[index]
            logits = row.tolist() if hasattr(row, "tolist") else list(row)
            rows.append((logits, tokens[index + 1]))
        raw = curvature(rows) if rows else 0.0
        return ForwardResult(len(tokens), raw)
