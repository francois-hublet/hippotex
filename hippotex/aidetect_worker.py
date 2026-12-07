"""Binoculars scoring worker (run as ``python -m hippotex.aidetect_worker``).

Implements the score of Hans et al., "Spotting LLMs With Binoculars: Zero-Shot
Detection of Machine-Generated Text" (ICML 2024), following the reference code
at https://github.com/ahans30/Binoculars (BSD-3-Clause), metrics.py/detector.py:

    score = log-perplexity of the text under the performer model
            / cross-perplexity of the performer's predictions under the observer's

Low scores mean "machine-like".  It runs in its own process so that torch never
loads into the editor: the UI stays responsive and the memory is returned when
the feature is switched off.

Protocol (JSON lines).  stdin:  {"key": str, "text": str} per text, or {"cmd": "quit"}.
stdout: {"type": "status"|"ready"|"score"|"error", ...}.
"""
import argparse
import json
import os
import sys


def emit(**msg):
    sys.stdout.write(json.dumps(msg) + "\n")
    sys.stdout.flush()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--observer", required=True)
    ap.add_argument("--performer", required=True)
    ap.add_argument("--max-tokens", type=int, default=512)
    ap.add_argument("--dtype", default="auto", choices=["auto", "bfloat16", "float32"])
    a = ap.parse_args()
    try:
        os.nice(10)              # never compete with the editor for the CPU
    except OSError:
        pass
    emit(type="status", text="loading torch…")
    try:
        import torch
        from transformers import AutoModelForCausalLM, AutoTokenizer
    except ImportError as e:
        emit(type="error", text=f"missing dependency: {e.name} (install with ./install.sh --ai-detect)",
             missing=True)
        return
    torch.set_grad_enabled(False)
    torch.set_num_threads(max(1, (os.cpu_count() or 2) - 2))
    if torch.cuda.is_available():
        dev1 = "cuda:0"
        dev2 = "cuda:1" if torch.cuda.device_count() > 1 else dev1
    elif getattr(torch.backends, "mps", None) and torch.backends.mps.is_available():
        dev1 = dev2 = "mps"
    else:
        dev1 = dev2 = "cpu"
    if a.dtype == "auto":
        dtype = torch.bfloat16 if dev1.startswith("cuda") else torch.float32
    else:
        dtype = getattr(torch, a.dtype)
    token = os.environ.get("HF_TOKEN")
    try:
        emit(type="status", text=f"loading {a.observer} (first use downloads it)…")
        tok = AutoTokenizer.from_pretrained(a.observer, token=token)
        tok2 = AutoTokenizer.from_pretrained(a.performer, token=token)
        if tok.get_vocab() != tok2.get_vocab():
            emit(type="error", text=f"{a.observer} and {a.performer} do not share a tokenizer")
            return
        if not tok.pad_token:
            tok.pad_token = tok.eos_token
        observer = AutoModelForCausalLM.from_pretrained(a.observer, torch_dtype=dtype,
                                                        token=token).to(dev1).eval()
        emit(type="status", text=f"loading {a.performer}…")
        performer = AutoModelForCausalLM.from_pretrained(a.performer, torch_dtype=dtype,
                                                         token=token).to(dev2).eval()
    except Exception as e:  # noqa: BLE001 - report anything (network, OOM, …) to the UI
        emit(type="error", text=f"could not load the models: {e}")
        return
    emit(type="ready", device=dev1 if dev1 == dev2 else f"{dev1}+{dev2}", dtype=str(dtype)[6:])

    ce = torch.nn.CrossEntropyLoss(reduction="none")

    @torch.inference_mode()
    def score(text):
        enc = tok([text], return_tensors="pt", truncation=True, max_length=a.max_tokens,
                  return_token_type_ids=False)
        ids = enc.input_ids
        if ids.shape[1] < 2:
            return None, 0
        obs = observer(**enc.to(dev1)).logits
        perf = performer(**enc.to(dev2)).logits.to(dev1)
        ids = ids.to(dev1)
        mask = enc.attention_mask.to(dev1)
        # perplexity (metrics.perplexity): performer log-loss of the actual next tokens
        sl = perf[..., :-1, :].contiguous().float()
        lab = ids[..., 1:].contiguous()
        m = mask[..., 1:].contiguous()
        ppl = (ce(sl.transpose(1, 2), lab) * m).sum(1) / m.sum(1)
        # cross-perplexity (metrics.entropy): performer log-loss against observer's distribution
        vocab = obs.shape[-1]
        p = torch.softmax(obs.float(), dim=-1).view(-1, vocab)
        q = perf.float().view(-1, vocab)
        x = ce(input=q, target=p).view(-1, perf.shape[-2])
        pad = (ids != tok.pad_token_id).to(x.dtype)
        x_ppl = (x * pad).sum(1) / pad.sum(1)
        return float((ppl / x_ppl)[0]), int(ids.shape[1])

    for line in sys.stdin:
        try:
            req = json.loads(line)
        except ValueError:
            continue
        if req.get("cmd") == "quit":
            break
        try:
            s, n = score(req["text"])
            emit(type="score", key=req["key"], score=s, tokens=n)
        except Exception as e:  # noqa: BLE001
            emit(type="score", key=req["key"], score=None, tokens=0, error=str(e))


if __name__ == "__main__":
    main()
