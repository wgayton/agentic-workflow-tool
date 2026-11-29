"""CPU backend for the Memorilla service.

Why this file exists: upstream ``memorilla.vllm.MemoryVLLM`` decodes with vLLM,
which needs CUDA, and its embedding path also starts a vLLM engine. The memory
module and the token-injection code are plain PyTorch, and upstream ships a
transformers decoder wrapper (``memorilla.llm.MemoryLLM``) that runs with SDPA
attention — so a CPU path is possible by reusing those pieces.

What is upstream vs. ours:

* upstream: ``MemoryModule``, ``MemoryLLM``/``inject_memory``, ``prepare_tokenizer``,
  ``build_messages``/``apply_chat_template``.
* ours (this file): the CPU encoder (Qwen3-Embedding-4B via transformers with
  last-token pooling) and the glue that turns ``MemoryLLM`` into an ``answer``.
  These are approximations of upstream's vLLM ``task="embed"`` path — shape and
  sanity are checked, numeric equivalence with the GPU path is NOT verified
  (no CUDA host available); see docs/07 §6.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import torch
import torch.nn.functional as F

MEMORILLA_TASK = os.getenv("MEMORILLA_TASK", "pmv2")
MEMORILLA_MODEL = os.getenv("MEMORILLA_MODEL", "memorilla/Memorilla-Qwen3-8B")
MEMORILLA_CKPT = os.getenv("MEMORILLA_CHECKPOINT", "")
MEMORILLA_MAX_TOKENS = int(os.getenv("MEMORILLA_MAX_TOKENS", "16"))


def _defaults() -> tuple[str, str]:
    from memorilla.paths import DEFAULT_DECODER, DEFAULT_ENCODER

    return DEFAULT_DECODER, DEFAULT_ENCODER


class CpuMemoryModel:
    """Answer questions over a document collection on CPU.

    Same ``answer(question, documents, system_prompt)`` contract as
    ``MemoryVLLM`` so the service can pick either backend at startup.
    """

    def __init__(
        self,
        checkpoint: str | None = None,
        cache_dir: str | None = None,
        max_new_tokens: int = 256,
    ) -> None:
        from memorilla.llm import MemoryLLM
        from memorilla.memory import MemoryModule

        ckpt = checkpoint or MEMORILLA_CKPT or MEMORILLA_MODEL
        subfolder = MEMORILLA_TASK if "/" in ckpt else None
        decoder, encoder_id = _defaults()
        self.encoder_id = encoder_id
        self.max_new_tokens = max_new_tokens
        self.memory_token_budget = MEMORILLA_MAX_TOKENS

        # Resolve the checkpoint exactly like upstream MemoryVLLM.from_pretrained:
        # a Hub repo id is downloaded (only the subfolder), a local path is used
        # as-is; MemoryModule.from_pretrained takes ONE path argument.
        from huggingface_hub import snapshot_download

        path = Path(ckpt).expanduser()
        if not path.exists():
            patterns = [f"{subfolder}/*"] if subfolder else None
            path = Path(snapshot_download(repo_id=ckpt, allow_patterns=patterns, cache_dir=cache_dir))

        # memory module + frozen decoder (transformers, SDPA attention, CPU)
        self.memory = MemoryModule.from_pretrained(path / subfolder if subfolder else path)
        self.wrapper = MemoryLLM(
            decoder=decoder,
            memory=self.memory,
            attn_implementation="sdpa",
            cache_dir=cache_dir,
            dtype=torch.float32,  # CPU: float32 is faster and avoids bf16 gaps
        )
        self.wrapper.eval()
        self.tokenizer = self.wrapper.tokenizer
        self.memory_token_id = self.wrapper.memory_token_id

        # encoder (ours; see module docstring)
        from transformers import AutoModel, AutoTokenizer

        self.encoder_tok = AutoTokenizer.from_pretrained(encoder_id, cache_dir=cache_dir)
        self.encoder = AutoModel.from_pretrained(encoder_id, cache_dir=cache_dir, torch_dtype=torch.float32)
        self.encoder.eval()

    # ------------------------------------------------------------------ encoder
    def embed(self, texts: list[str]) -> torch.Tensor:
        """Embed texts with last-token pooling, L2-normalised (our CPU encoder)."""
        if not texts:
            return torch.zeros((0, 0))
        batch = self.encoder_tok(texts, padding=True, truncation=True, return_tensors="pt")
        with torch.inference_mode():
            hidden = self.encoder(**batch).last_hidden_state
            idx = batch["attention_mask"].sum(dim=1) - 1
            pooled = hidden[torch.arange(len(texts)), idx]
            return F.normalize(pooled, p=2, dim=1)

    # ------------------------------------------------------------------- answer
    def answer(
        self,
        question: str,
        documents: list[str],
        system_prompt: str | None = None,
    ) -> str:
        """Answer one question from a document collection."""
        from memorilla.data import DEFAULT_SYSTEM_PROMPT, apply_chat_template, build_messages

        if not documents:
            raise ValueError("Memorilla needs at least one document")
        # Match the memory module's parameter dtype (its checkpoint is bfloat16;
        # a float32/bf16 mix raises "mat1 and mat2 must have the same dtype").
        dtype = next(self.memory.parameters()).dtype
        doc_embeds = self.embed(documents).to(dtype)
        question_embeds = self.embed([question]).to(dtype)
        num = self.memory.num_memories
        messages = build_messages(question, system_prompt or DEFAULT_SYSTEM_PROMPT, num_memories=num)
        prompt = apply_chat_template(self.tokenizer, messages, add_generation_prompt=True)
        inputs = self.tokenizer(prompt, return_tensors="pt")

        with torch.inference_mode():
            memory_tokens = self.memory(
                doc_embeds[None],
                torch.zeros(1, len(documents), dtype=torch.bool),
                question_embeds,
            )
            embeds = self.wrapper.text_model.get_input_embeddings()(inputs["input_ids"])
            from memorilla.llm import inject_memory

            embeds = inject_memory(embeds, memory_tokens, inputs["input_ids"], self.memory_token_id)
            out = self.wrapper.text_model.generate(
                inputs_embeds=embeds,
                attention_mask=inputs["attention_mask"],
                max_new_tokens=self.max_new_tokens,
                do_sample=False,
                pad_token_id=self.tokenizer.eos_token_id,
            )
        return self.tokenizer.decode(out[0], skip_special_tokens=True).strip()


def available() -> dict[str, Any]:
    """Report why this backend can or cannot run (used for /health)."""
    try:
        import memorilla  # noqa: F401
        import transformers  # noqa: F401
        import torch  # noqa: F401
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "reason": f"imports failed: {type(exc).__name__}: {exc}"[:300]}
    if torch.cuda.is_available():
        return {"ok": True, "note": "CUDA present — the service prefers the vLLM backend"}
    return {"ok": True, "note": "CPU backend (memory module + transformers decoder)"}