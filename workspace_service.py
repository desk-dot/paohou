"""Application workflows: idempotent run saving, report archiving and task checkpoints."""
from analysis_tools import validate_record, calculate_metrics, local_review
from history_store import DuplicateRunError
from investigation import run_case, start_case, case_markdown, export_case
from training_analytics import period_report, filter_runs


def same_record(a, b):
    return validate_record(a) == validate_record(b)


def ensure_run(store, raw, metadata, run_id=None):
    """Save on explicit generation; UI reruns never call this implicitly."""
    validate_record(raw)
    rows = store.list_runs()
    if run_id is not None:
        existing = next((r for r in rows if r["id"] == run_id), None)
        if existing is None:
            raise ValueError("当前记录已被删除，请重新载入或另存为新的跑步")
        store.update(run_id, raw, **metadata)
        return run_id
    for row in rows:
        if row["run_date"] == metadata["run_date"] and same_record(row["record"], raw):
            store.update(row["id"], raw, **metadata)
            return row["id"]
    try:
        return store.add(raw, **metadata)
    except DuplicateRunError:
        for row in store.list_runs():
            if row["run_date"] == metadata["run_date"] and same_record(row["record"], raw):
                return row["id"]
        raise


def archive_review(store, *, raw, metadata, text, trace, kind, run_id=None, model=""):
    run_id = ensure_run(store, raw, metadata, run_id)
    ident = store.save_report(kind=kind, title=f"{metadata['run_date']} · {kind} 跑步复盘",
                             run_date=metadata["run_date"], body=text,
                             snapshot={"record": raw, "metadata": metadata, "run_id": run_id, "model": model},
                             trace=trace)
    return run_id, ident


def offline_review(store, raw, metadata, run_id=None):
    metrics = calculate_metrics(validate_record(raw))
    text = local_review(metrics)
    trace = [{"step": "local_analysis", "result": metrics}]
    saved_id, report_id = archive_review(store, raw=raw, metadata=metadata, text=text,
                                        trace=trace, kind="local", run_id=run_id)
    return {"run_id": saved_id, "report_id": report_id, "text": text, "trace": trace}


def archive_period(store, end, days=28):
    rows = store.list_runs()
    text = period_report(rows, end, days)
    return store.save_report(kind="period", title=f"截至 {end} 的 {days} 天阶段复盘", run_date=end,
                             body=text, snapshot={"end": end, "days": days, "history": rows}, trace=[])


def new_investigation(store, raw, metadata, goal, context, run_id=None, model="", service=""):
    run_id = ensure_run(store, raw, metadata, run_id)
    history = [r for r in filter_runs(store.list_runs(), end=metadata["run_date"]) if r["id"] != run_id]
    # Latest 1000 bounds storage and tool payloads; every tool works on this frozen snapshot.
    history = history[-1000:]
    case = start_case(raw, metadata, history, goal, context)
    case.update(source_run_id=run_id, goals=store.list_goals(), observations=store.list_observations(),
                context=context[:4000], model_name=model, service_url=service)
    from longterm_agent import freeze_longterm
    case["longterm"] = freeze_longterm(store, metadata["run_date"])
    ident, revision = store.save_case(case)
    return case, ident, revision, run_id


def advance_investigation(store, client, case, ident, revision, answer=None):
    # Reject stale state before invoking a paid remote API.
    _, current_revision = store.get_case(ident)
    if current_revision != revision:
        raise ValueError("任务已在另一窗口更新，请重新载入后继续")
    version = [revision]
    def checkpoint(state):
        _, version[0] = store.save_case(state, ident, version[0])
    run_case(client, case, answer, checkpoint=checkpoint)
    # Also save terminal states when the model failed before returning any tool results.
    checkpoint(case)
    if case["status"] == "complete":
        store.save_report(kind="investigation", title=case["goal"][:200],
                          run_date=case["metadata"]["run_date"], body=case_markdown(case),
                          snapshot={"record": case["current"], "metadata": case["metadata"],
                                    "case_id": ident, "model": case.get("model_name", "")},
                          trace=export_case(case))
    return version[0]


def cancel_investigation(store, ident, revision):
    case, current_revision = store.get_case(ident)
    if current_revision != revision:
        raise ValueError("任务版本已变更，请刷新")
    if case["status"] not in ("waiting", "running", "failed"):
        raise ValueError("该任务无法取消")
    case["status"] = "cancelled"
    case["trace"].append({"step": "cancelled_by_user"})
    return store.save_case(case, ident, revision)
