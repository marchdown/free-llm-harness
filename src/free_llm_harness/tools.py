from __future__ import annotations

import ast
import random
import time
import uuid
from typing import Dict, List

DEFAULT_TOOL_NAMES = ["get_time", "math_eval", "sleep", "random_int", "uuid4"]


def now_iso() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat()


def safe_eval_math(expression: str) -> float:
    allowed_nodes = (
        ast.Expression,
        ast.BinOp,
        ast.UnaryOp,
        ast.Add,
        ast.Sub,
        ast.Mult,
        ast.Div,
        ast.Mod,
        ast.Pow,
        ast.UAdd,
        ast.USub,
        ast.Constant,
        ast.Load,
    )

    tree = ast.parse(expression, mode="eval")
    for node in ast.walk(tree):
        if not isinstance(node, allowed_nodes):
            raise ValueError(f"Unsupported math syntax: {type(node).__name__}")
    return float(eval(compile(tree, "<math_eval>", "eval"), {"__builtins__": {}}, {}))


def builtin_tool_specs(allowed_tools: List[str]) -> List[Dict]:
    specs = {
        "get_time": {
            "type": "function",
            "function": {
                "name": "get_time",
                "description": "Return current UTC time and Unix timestamp.",
                "parameters": {"type": "object", "properties": {}},
            },
        },
        "math_eval": {
            "type": "function",
            "function": {
                "name": "math_eval",
                "description": "Safely evaluate arithmetic expression.",
                "parameters": {
                    "type": "object",
                    "properties": {"expression": {"type": "string"}},
                    "required": ["expression"],
                },
            },
        },
        "sleep": {
            "type": "function",
            "function": {
                "name": "sleep",
                "description": "Sleep for N seconds.",
                "parameters": {
                    "type": "object",
                    "properties": {"seconds": {"type": "number", "minimum": 0, "maximum": 10}},
                    "required": ["seconds"],
                },
            },
        },
        "random_int": {
            "type": "function",
            "function": {
                "name": "random_int",
                "description": "Return random integer in inclusive range.",
                "parameters": {
                    "type": "object",
                    "properties": {"min": {"type": "integer"}, "max": {"type": "integer"}},
                    "required": ["min", "max"],
                },
            },
        },
        "uuid4": {
            "type": "function",
            "function": {
                "name": "uuid4",
                "description": "Generate UUIDv4.",
                "parameters": {"type": "object", "properties": {}},
            },
        },
    }
    return [specs[name] for name in allowed_tools if name in specs]


def run_builtin_tool(name: str, args: Dict) -> Dict:
    if name == "get_time":
        return {"utc": now_iso(), "epoch": time.time()}
    if name == "math_eval":
        expression = str(args.get("expression", "")).strip()
        if not expression:
            raise ValueError("'expression' is required")
        return {"expression": expression, "value": safe_eval_math(expression)}
    if name == "sleep":
        seconds = float(args.get("seconds", 0))
        if seconds < 0 or seconds > 10:
            raise ValueError("'seconds' must be between 0 and 10")
        time.sleep(seconds)
        return {"slept_seconds": seconds}
    if name == "random_int":
        low = int(args.get("min"))
        high = int(args.get("max"))
        if low > high:
            raise ValueError("'min' must be <= 'max'")
        return {"value": random.randint(low, high), "min": low, "max": high}
    if name == "uuid4":
        return {"value": str(uuid.uuid4())}
    raise ValueError(f"Unknown tool: {name}")
