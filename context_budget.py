"""Validação conservadora do orçamento de contexto antes da inferência."""
import argparse
import json
from pathlib import Path


def estimate_tokens(text: str) -> int:
    """Estima tokens sem depender do tokenizer específico do modelo."""
    if not isinstance(text, str):
        raise TypeError('text deve ser uma string.')
    if not text:
        return 0
    return max(1, (len(text.encode('utf-8')) + 3) // 4)


def validate_context(text: str, *, context_window: int, max_output_tokens: int,
                     tool_tokens: int = 0, margin_tokens: int = 256) -> dict:
    """Retorna um diagnóstico explícito, sem truncar ou modificar o histórico."""
    values = (context_window, max_output_tokens, tool_tokens, margin_tokens)
    if any(isinstance(value, bool) or not isinstance(value, int) for value in values):
        raise ValueError('Os limites devem ser inteiros.')
    if context_window <= 0 or max_output_tokens <= 0 or tool_tokens < 0 or margin_tokens < 0:
        raise ValueError('Limites de contexto inválidos.')
    input_tokens = estimate_tokens(text)
    required_tokens = input_tokens + tool_tokens + max_output_tokens + margin_tokens
    remaining_tokens = context_window - input_tokens - tool_tokens - margin_tokens
    return {
        'status': 'PASS' if required_tokens <= context_window else 'EXCEEDED',
        'method': 'heuristic_utf8_bytes_per_4',
        'context_window': context_window,
        'input_tokens_estimated': input_tokens,
        'tool_tokens_reserved': tool_tokens,
        'output_tokens_reserved': max_output_tokens,
        'margin_tokens_reserved': margin_tokens,
        'required_tokens_estimated': required_tokens,
        'remaining_output_tokens': max(0, remaining_tokens),
        'excess_tokens': max(0, required_tokens - context_window),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description='Valida o orçamento de contexto do harness.')
    parser.add_argument('--text-file', type=Path, required=True)
    parser.add_argument('--context-window', type=int, required=True)
    parser.add_argument('--max-output-tokens', type=int, required=True)
    parser.add_argument('--tool-tokens', type=int, default=0)
    parser.add_argument('--margin-tokens', type=int, default=256)
    args = parser.parse_args()
    result = validate_context(
        args.text_file.read_text(encoding='utf-8'),
        context_window=args.context_window,
        max_output_tokens=args.max_output_tokens,
        tool_tokens=args.tool_tokens,
        margin_tokens=args.margin_tokens,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result['status'] == 'PASS' else 2


if __name__ == '__main__':
    raise SystemExit(main())
