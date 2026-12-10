import os
import queue


class ContextTooLong(Exception):
    pass


class ForwardResult:
    def __init__(self, token_count, raw):
        self.token_count = token_count
        self.raw = raw


class LlamaForward:
    def __init__(self, model_path, n_threads=None):
        from llama_cpp import Llama

        self.model_path = model_path
        self.model_name = os.path.basename(model_path)
        kwargs = {"model_path": model_path, "logits_all": True, "verbose": False}
        if n_threads:
            kwargs["n_threads"] = n_threads
            kwargs["n_threads_batch"] = n_threads
        self.llm = Llama(**kwargs)
        n_ctx = getattr(self.llm, "n_ctx", None)
        self.n_ctx = n_ctx() if callable(n_ctx) else int(n_ctx or 0)
        self.workers = 1

    def run(self, text):
        from scorer.curvature import curvature_matrix

        tokens = self.llm.tokenize(text.encode("utf-8"), add_bos=True)
        if self.n_ctx and len(tokens) > self.n_ctx:
            raise ContextTooLong()
        self.llm.reset()
        self.llm.eval(tokens)
        if len(tokens) < 2:
            return ForwardResult(len(tokens), 0.0)
        logits = self.llm.scores[: len(tokens) - 1]
        raw = curvature_matrix(logits, tokens[1:])
        return ForwardResult(len(tokens), raw)


class ForwardPool:
    def __init__(self, forwards):
        self._idle = queue.Queue()
        for forward in forwards:
            self._idle.put(forward)
        self.workers = len(forwards)
        self.model_name = forwards[0].model_name

    def run(self, text):
        forward = self._idle.get()
        try:
            return forward.run(text)
        finally:
            self._idle.put(forward)
