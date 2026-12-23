"""命令行入口：analyze / review / run / eval / demo / make-sample。"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

from . import __version__
from .backend_factory import BackendConfigError, build_backend
from .backends import RuleBasedBackend
from .config import ConfigError, LLMSettings, load_dotenv
from .paths import DEFAULT_DATA_DIR, DEFAULT_OUTPUT_DIR, DEFAULT_POLICY_PATH
from .pipeline import analyze_tickets, load_queue, save_queue
from .prompts import PromptError, resolve_prompt_versions
from .providers import LLMError
from .review_server import serve_review
from .review_state import ReviewError


def _add_analysis_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--provider",
        choices=("auto", "mock", "openai"),
        default="auto",
        help="auto：有 LLM 配置就用真实 LLM，否则规则演示；mock：强制规则演示；openai：强制 OpenAI 兼容接口",
    )
    parser.add_argument(
        "--policy",
        default=str(DEFAULT_POLICY_PATH),
        help="店铺售后政策 Markdown 文件（仅真实 LLM 回复草稿时使用）",
    )
    parser.add_argument("--max-message-chars", type=int, default=3000, help="单条用户消息送入模型的最大字符数")
    parser.add_argument("--quiet", action="store_true", help="不打印逐条分析进度")


def _add_review_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--host", default="127.0.0.1", help="审核台监听地址（默认仅本机）")
    parser.add_argument("--port", type=int, default=8765, help="审核台端口，0 表示自动选择")
    parser.add_argument("--no-browser", action="store_true", help="不自动打开浏览器")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m ticket_triage",
        description="电商售后 / 评价工单分流：Excel 输入 → AI 分类提取起草 → 人工确认 → 导出 Excel",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p_analyze = sub.add_parser("analyze", help="批量分析 Excel，生成待审核队列 JSON")
    p_analyze.add_argument("--input", "-i", required=True, help="输入 Excel（含 客户消息 / 渠道 / 工单编号 / 订单号（可选）列）")
    p_analyze.add_argument("--output", "-o", default=str(DEFAULT_OUTPUT_DIR / "review_queue.json"), help="输出队列 JSON")
    _add_analysis_args(p_analyze)
    p_analyze.set_defaults(func=cmd_analyze)

    p_review = sub.add_parser("review", help="启动本地人工审核台并导出 Excel")
    p_review.add_argument("--queue", required=True, help="analyze 生成的队列 JSON")
    p_review.add_argument("--output", "-o", default=None, help="导出 Excel 路径（默认与队列同目录的 reviewed_tickets.xlsx）")
    _add_review_args(p_review)
    p_review.set_defaults(func=cmd_review)

    p_run = sub.add_parser("run", help="分析并启动人工审核台（analyze + review）")
    p_run.add_argument("--input", "-i", required=True, help="输入 Excel")
    p_run.add_argument("--queue", default=str(DEFAULT_OUTPUT_DIR / "review_queue.json"), help="队列 JSON 路径")
    p_run.add_argument("--output", "-o", default=str(DEFAULT_OUTPUT_DIR / "reviewed_tickets.xlsx"), help="导出 Excel 路径")
    _add_analysis_args(p_run)
    _add_review_args(p_run)
    p_run.set_defaults(func=cmd_run)

    p_eval = sub.add_parser("eval", help="在带期望答案的 Excel 上运行评测")
    p_eval.add_argument("--input", "-i", required=True, help="带 期望分类 / 期望诉求 / 期望订单号 列的 Excel")
    p_eval.add_argument("--output", "-o", default=str(DEFAULT_OUTPUT_DIR / "eval_report.json"), help="评测报告 JSON")
    _add_analysis_args(p_eval)
    p_eval.set_defaults(func=cmd_eval)

    p_demo = sub.add_parser("demo", help="用内置合成样例（规则演示，不调用大模型）启动审核台")
    p_demo.add_argument("--queue", default=str(DEFAULT_OUTPUT_DIR / "demo_review_queue.json"), help="演示队列 JSON")
    p_demo.add_argument("--output", "-o", default=str(DEFAULT_OUTPUT_DIR / "demo_reviewed_tickets.xlsx"), help="演示导出 Excel")
    p_demo.add_argument("--quiet", action="store_true", help="不打印逐条分析进度")
    _add_review_args(p_demo)
    p_demo.set_defaults(func=cmd_demo)

    p_sample = sub.add_parser("make-sample", help="生成合成演示数据与评测集")
    p_sample.add_argument("--out", default=str(DEFAULT_DATA_DIR), help="输出目录")
    p_sample.set_defaults(func=cmd_make_sample)

    return parser


def _progress_printer(index: int, total: int, ticket: Any) -> None:
    print(f"分析 {index}/{total}：{ticket.ticket_id}", file=sys.stderr, flush=True)


def _load_backend(args: argparse.Namespace) -> tuple[Any, list[str], LLMSettings | None]:
    settings: LLMSettings | None = None
    if args.provider != "mock":
        settings = LLMSettings.from_env()
    backend, warnings = build_backend(
        args.provider,
        settings=settings,
        policy_path=args.policy,
    )
    meta_settings = None if isinstance(backend, RuleBasedBackend) else settings
    return backend, warnings, meta_settings


def _print_analysis_summary(queue: dict[str, Any], queue_path: Path | str, warnings: list[str]) -> None:
    meta = queue.get("meta") or {}
    usage = meta.get("token_usage") or {}
    print(f"已分析 {meta.get('total_tickets', 0)} 条工单 -> {Path(queue_path)}")
    for warning in warnings:
        print(f"提示：{warning}")
    provider = meta.get("provider", "")
    if provider == "demo-rules":
        print("注意：当前是规则演示模式，未调用大模型；结果不代表 LLM 效果。")
    else:
        versions = meta.get("prompt_versions") or {}
        version_text = " / ".join(f"{key}={value}" for key, value in versions.items())
        print(f"后端：{provider} / {meta.get('model', '')}")
        if version_text:
            print(f"提示词版本：{version_text}")
    if usage.get("input_tokens") is not None or usage.get("output_tokens") is not None:
        cost = meta.get("estimated_cost")
        cost_text = f"{cost:.6f} {meta.get('price_currency', 'CNY')}" if isinstance(cost, (int, float)) else "未配置单价"
        print(
            f"Token：输入 {usage.get('input_tokens')} / 输出 {usage.get('output_tokens')}，"
            f"估算费用：{cost_text}"
        )


def cmd_analyze(args: argparse.Namespace) -> int:
    from .excel_io import load_tickets

    tickets = load_tickets(args.input)
    backend, warnings, meta_settings = _load_backend(args)
    prompts = resolve_prompt_versions()
    progress = None if args.quiet else _progress_printer
    queue = analyze_tickets(
        tickets,
        backend,
        max_message_chars=args.max_message_chars,
        settings=meta_settings,
        extra_meta={
            "input_file": Path(args.input).name,
            "policy_file": Path(args.policy).name,
            "prompt_files": prompts if not isinstance(backend, RuleBasedBackend) else {},
        },
        progress=progress,
    )
    save_queue(args.output, queue)
    _print_analysis_summary(queue, args.output, warnings)
    return 0


def _default_output_for_queue(queue_path: str | Path) -> Path:
    return Path(queue_path).parent / "reviewed_tickets.xlsx"


def cmd_review(args: argparse.Namespace) -> int:
    output = Path(args.output) if args.output else _default_output_for_queue(args.queue)
    # 提前加载一次，让缺文件/坏 JSON 在启动服务前就报清楚的错误。
    load_queue(args.queue)
    serve_review(
        args.queue,
        output,
        host=args.host,
        port=args.port,
        open_browser=not args.no_browser,
    )
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    from .excel_io import load_tickets

    tickets = load_tickets(args.input)
    backend, warnings, meta_settings = _load_backend(args)
    prompts = resolve_prompt_versions()
    progress = None if args.quiet else _progress_printer
    queue = analyze_tickets(
        tickets,
        backend,
        max_message_chars=args.max_message_chars,
        settings=meta_settings,
        extra_meta={
            "input_file": Path(args.input).name,
            "policy_file": Path(args.policy).name,
            "prompt_files": prompts if not isinstance(backend, RuleBasedBackend) else {},
        },
        progress=progress,
    )
    save_queue(args.queue, queue)
    _print_analysis_summary(queue, args.queue, warnings)
    serve_review(
        args.queue,
        args.output,
        host=args.host,
        port=args.port,
        open_browser=not args.no_browser,
    )
    return 0


def cmd_eval(args: argparse.Namespace) -> int:
    from .eval import evaluate_cases, load_eval_cases, save_eval_report

    cases = load_eval_cases(args.input)
    backend, warnings, meta_settings = _load_backend(args)
    progress = None if args.quiet else _progress_printer
    report = evaluate_cases(
        cases,
        backend,
        settings=meta_settings,
        max_message_chars=args.max_message_chars,
        dataset_name=Path(args.input).name,
        progress=progress,
    )
    save_eval_report(args.output, report)
    for warning in warnings:
        print(f"提示：{warning}")
    print(f"评测完成：{report['total']} 条 -> {Path(args.output)}")
    print(f"分类准确率：{report['category']['correct']}/{report['total']} ({report['category']['accuracy'] * 100:.1f}%)")
    print(f"诉求准确率：{report['requested_action']['correct']}/{report['total']} ({report['requested_action']['accuracy'] * 100:.1f}%)")
    print(f"订单号准确率：{report['order_id']['correct']}/{report['total']} ({report['order_id']['accuracy'] * 100:.1f}%)")
    print(f"带复核标记：{report['flagged']['count']}/{report['total']}；调用错误：{report['call_errors']}")
    if report.get("note"):
        print(f"注意：{report['note']}")
    usage = report.get("usage") or {}
    if usage.get("input_tokens") is not None or usage.get("output_tokens") is not None:
        cost = usage.get("estimated_cost")
        cost_text = f"{cost:.6f} {usage.get('price_currency', 'CNY')}" if isinstance(cost, (int, float)) else "未配置单价"
        print(f"Token：输入 {usage.get('input_tokens')} / 输出 {usage.get('output_tokens')}，估算费用：{cost_text}")
    return 0


def cmd_demo(args: argparse.Namespace) -> int:
    from .excel_io import load_tickets
    from .sample_data import generate_all

    sample_path = DEFAULT_DATA_DIR / "sample_tickets.xlsx"
    if not sample_path.is_file():
        sample_path, _ = generate_all(DEFAULT_DATA_DIR)
    tickets = load_tickets(sample_path)
    backend = RuleBasedBackend()
    progress = None if args.quiet else _progress_printer
    queue = analyze_tickets(
        tickets,
        backend,
        max_message_chars=3000,
        settings=None,
        extra_meta={"input_file": sample_path.name, "policy_file": "未使用（规则演示）", "prompt_files": {}},
        progress=progress,
    )
    save_queue(args.queue, queue)
    print("演示模式：使用内置合成样例 + 规则分析（不调用大模型）。")
    print(f"演示队列 -> {Path(args.queue)}")
    serve_review(
        args.queue,
        args.output,
        host=args.host,
        port=args.port,
        open_browser=not args.no_browser,
    )
    return 0


def cmd_make_sample(args: argparse.Namespace) -> int:
    from .sample_data import generate_all

    sample_path, eval_path = generate_all(args.out)
    print(f"已生成演示输入：{sample_path}")
    print(f"已生成评测集：{eval_path}")
    return 0


def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except (BackendConfigError, ConfigError, PromptError, LLMError, ReviewError, FileNotFoundError, ValueError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\n已取消。", file=sys.stderr)
        return 130
    except BrokenPipeError:
        return 1
