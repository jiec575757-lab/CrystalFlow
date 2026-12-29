"""One local, CPU-only inference in the planner's isolated Python environment."""
import json
from pathlib import Path
import sys

from llama_cpp import Llama, LlamaGrammar


def main():
    request = json.load(sys.stdin)
    model = Llama(model_path=str(Path(sys.argv[1])), n_ctx=6144, n_gpu_layers=0,
                  n_threads=7, n_threads_batch=12, n_batch=512, verbose=False)
    # Qwen3 Instruct 2507 uses ChatML without a thinking prefix.
    prompt = (f"<|im_start|>system\n{request['system']}<|im_end|>\n"
              f"<|im_start|>user\n{request['user']}<|im_end|>\n<|im_start|>assistant\n")
    grammar = LlamaGrammar.from_json_schema(json.dumps(request["schema"], ensure_ascii=False),
                                             verbose=False)
    result = model(prompt, max_tokens=850, grammar=grammar, temperature=0, seed=42,
                   repeat_penalty=1.05, stop=["<|im_end|>"])
    choice = result["choices"][0]
    if choice["finish_reason"] != "stop":
        raise ValueError("Incomplete plan")
    json.dump(json.loads(choice["text"]), sys.stdout, ensure_ascii=False)


if __name__ == "__main__":
    main()
