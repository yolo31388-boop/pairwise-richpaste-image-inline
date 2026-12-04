"""richpaste 六项修复的仓库内行为测试（在 15 个契约用例之外补充真实断言）。

运行：python -m pytest -q

对应题目给出的六条修复要求：
尺寸按容器约束 / 光标按插入位置后 / 空行按结构清理 /
实例按独立副本 / 失败按占位替换 / 上传按结果回填。
"""

import json

import pytest

import web.richpaste as mod

ENTRIES = [
    "rpi_size_constrain",
    "rpi_caret_after",
    "rpi_emptyline_clean",
    "rpi_instance_copy",
    "rpi_fail_replace",
    "rpi_upload_fill",
    "load_richpaste",
    "build_richpaste",
    "render_richpaste",
    "validate_richpaste",
    "metrics_richpaste",
    "audit_richpaste",
    "fallback_richpaste",
    "determinism_richpaste",
    "replay_richpaste",
]


# ---------------------------------------------------------------- 契约健壮性

@pytest.mark.parametrize("name", ENTRIES)
def test_all_entries_demo_return_ok_dict(name):
    result = getattr(mod, name)(1)
    assert isinstance(result, dict)
    assert result.get("ok") is True


@pytest.mark.parametrize("name", ENTRIES)
def test_all_entries_tolerate_empty_none_and_garbage(name):
    fn = getattr(mod, name)
    assert isinstance(fn(), dict)
    assert isinstance(fn(None), dict)
    assert isinstance(fn({"x": [None, 1, object()], "value": object()}), dict)


# ---------------------------------------------------------------- 1. 尺寸按容器约束

def test_size_scenario_canonical_numbers_and_evidence():
    r = mod.rpi_size_constrain(1)
    assert r["ok"] is True and r["fix_verified"] is True
    assert r["requirement_id"] == "size-constrain"
    wide, tall, small = r["cases"]
    assert wide["fixed"]["width"] == 720 and wide["fixed"]["height"] == 480
    assert wide["fixed"]["constrained_by"] == "width"
    assert wide["legacy"]["overflow_x"] == 2280 and wide["legacy"]["fits"] is False
    assert tall["fixed"]["width"] == 168 and tall["fixed"]["height"] == 560
    assert tall["fixed"]["constrained_by"] == "height"
    assert small["fixed"]["width"] == 120 and small["fixed"]["height"] == 90
    assert small["fixed"]["constrained_by"] == "none"
    assert r["legacy"]["oversized"] == ["shot-wide.png", "shot-tall.png"]
    assert r["fixed"]["oversized_count"] == 0 and r["fixed"]["all_fit"] is True
    assert "max-width: 100%" in r["rendered_html"]
    assert all(c["ok"] for c in r["checks"])


def test_constrain_size_pure_math():
    c = mod.constrain_size(3000, 2000, 720)
    assert (c["width"], c["height"], c["constrained_by"]) == (720, 480, "width")
    assert abs(c["scale"] - 0.24) < 1e-6
    t = mod.constrain_size(900, 3000, 720, 560)
    assert (t["width"], t["height"], t["constrained_by"]) == (168, 560, "height")
    s = mod.constrain_size(120, 90, 720)
    assert (s["width"], s["height"], s["constrained_by"]) == (120, 90, "none")
    # 默认不放大小图
    tiny = mod.constrain_size(50, 50, 720)
    assert (tiny["width"], tiny["height"]) == (50, 50)
    up = mod.constrain_size(50, 50, 720, allow_upscale=True)
    assert (up["width"], up["height"]) == (720, 720)
    # 容器高度轴优先命中
    hb = mod.constrain_size(1000, 1000, 500, 100)
    assert (hb["width"], hb["height"], hb["constrained_by"]) == (100, 100, "height")


def test_size_custom_probe_runs():
    r = mod.rpi_size_constrain({"natural_width": 1200, "natural_height": 600,
                                "container_width": 300})
    assert r["ok"] is True and r["fix_verified"] is True
    assert r["custom_probe"]["width"] == 300 and r["custom_probe"]["height"] == 150


# ---------------------------------------------------------------- 2. 光标按插入位置后

def test_caret_scenario_ordering_evidence():
    r = mod.rpi_caret_after(1)
    assert r["fix_verified"] is True
    assert r["fixed"]["order"] == [
        "text:前文文字", "image:inst-caret-1", "text:图后文字"]
    assert r["fixed"]["text_before_image"] == "前文文字"
    assert r["fixed"]["text_after_image"] == "图后文字"
    assert r["legacy"]["order"] == [
        "text:前文文字图后文字", "image:inst-caret-1", "text:"]
    assert r["legacy"]["typed_lands_above"] is True
    assert r["mid_text_probe"]["order"] == [
        "text:AB", "image:inst-caret-mid", "text:XCDE"]
    assert r["block_probe"]["block_ids"] == [
        "p-first", "img-block-caret", "p-after"]
    assert r["block_probe"]["after_text"] == "第二段文字"
    assert all(c["ok"] for c in r["checks"])


def test_caret_engine_insert_and_type_directly():
    doc = mod.new_document([mod.paragraph_block("p", [mod.text_run("ABCD")])])
    caret = {"block_id": "p", "run_index": 0, "offset": 2}
    img = mod.make_image_node(
        {"name": "x.png", "natural_width": 10, "natural_height": 10,
         "data_uri": mod._clip_data_uri(1)}, instance_id="i1", as_run=True)
    ins = mod.insert_run_at_caret(doc, caret, img)
    assert ins["ok"] is True
    assert ins["caret"]["run_index"] == 2 and ins["caret"]["offset"] == 0
    mod.type_text_at_caret(doc, ins["caret"], "Z")
    order = mod.paragraph_token_order(doc["blocks"][0])
    assert mod._order_strings(order) == ["text:AB", "image:i1", "text:ZCD"]


def test_caret_block_level_creates_host_paragraph():
    doc = mod.new_document([mod.paragraph_block("p1", [mod.text_run("上一段")])])
    node = mod.make_image_node(
        {"name": "b.png", "natural_width": 100, "natural_height": 100,
         "data_uri": mod._clip_data_uri(2)}, instance_id="b1")
    doc["blocks"].append(node)
    host, caret = mod.ensure_paragraph_after(doc, "b1", block_id_new="p-host")
    assert [b["id"] for b in doc["blocks"]] == ["p1", "b1", "p-host"]
    mod.type_text_at_caret(doc, caret, "下一段")
    assert doc["blocks"][2]["runs"][0]["text"] == "下一段"


# ---------------------------------------------------------------- 3. 空行按结构清理

def test_emptyline_scenario_backspace_and_cleanup():
    r = mod.rpi_emptyline_clean(1)
    assert r["fix_verified"] is True
    assert r["legacy"]["backspaces_tried"] == 3
    assert r["legacy"]["lines_removed"] == 0
    assert r["legacy"]["blocks_after"] == 2
    assert r["fixed"]["backspace_action"] == "remove-empty-line"
    assert r["fixed"]["removed_line"] == "p-host"
    assert r["fixed"]["blocks_after"] == ["p-body"]
    assert r["fixed"]["consecutive_collapse"] == 2
    assert r["probes"]["consecutive"]["ids"] == ["p-content", "p-e1"]
    assert r["probes"]["sole_canvas"] == "keep-canvas"
    assert r["probes"]["run_merge_text"] == "前文后文"
    assert all(c["ok"] for c in r["checks"])


def test_backspace_removes_orphan_empty_line_by_structure():
    doc = mod.new_document([
        mod.paragraph_block("p-body", [mod.text_run("正文")]),
        mod.make_image_node(
            {"name": "d.png", "natural_width": 10, "natural_height": 10,
             "data_uri": mod._clip_data_uri(3)}, instance_id="img1"),
        mod.paragraph_block("p-host", [mod.text_run("")], origin="paste-host",
                          host_for="img1"),
    ])
    mod.delete_block_by_id(doc, "img1")
    caret = mod.caret_start_of_paragraph(doc["blocks"][1])
    res = mod.backspace_at_caret(doc, caret)
    assert res["action"] == "remove-empty-line"
    assert [b["id"] for b in doc["blocks"]] == ["p-body"]
    assert res["caret"]["block_id"] == "p-body" and res["caret"]["offset"] == 2


def test_cleanup_collapses_consecutive_empties_and_keeps_canvas():
    doc = mod.new_document([
        mod.paragraph_block("p1", [mod.text_run("a")]),
        mod.paragraph_block("e1", [mod.text_run("")]),
        mod.paragraph_block("e2", [mod.text_run("")]),
    ])
    out = mod.clean_empty_blocks(doc, max_consecutive=1)
    assert out["removed_count"] == 1
    assert [b["id"] for b in doc["blocks"]] == ["p1", "e1"]
    only = mod.new_document([mod.paragraph_block("e0", [mod.text_run("")])])
    bs = mod.backspace_at_caret(only, mod.caret_start_of_paragraph(only["blocks"][0]))
    assert bs["action"] == "keep-canvas" and len(only["blocks"]) == 1


# ---------------------------------------------------------------- 4. 实例按独立副本

def test_instance_copy_scenario_independence_and_cascade_contrast():
    r = mod.rpi_instance_copy(1)
    assert r["fix_verified"] is True
    assert r["fixed"]["distinct_instance_ids"] is True
    assert r["fixed"]["nodes_after_delete_first"] == 2
    assert r["fixed"]["remaining_ids"] == ["inst-0007-0002", "inst-0007-0003"]
    assert r["fixed"]["survivor_id"] == "inst-0007-0002"
    assert r["fixed"]["survivor_src_intact"] is True
    assert r["legacy"]["nodes_after_delete_one"] == 0
    assert r["legacy"]["cascade_removed"] == 2
    assert r["legacy"]["src_revoked"] is True
    assert r["legacy"]["broken_instances"] == 2
    mp = r["mixed_probe"]
    assert mp["created"] == 4 and mp["content_kinds"] == 2
    assert mp["remaining"] == ["mix-0009-0001", "mix-0009-0003", "mix-0009-0004"]
    assert mp["same_content_survivors"] == 2
    assert all(c["ok"] for c in r["checks"])


def test_instance_factory_ids_unique_and_store_refcount():
    clip = {"name": "a.png", "mime": "image/png",
            "data_uri": mod._clip_data_uri(5), "hash": mod._sha256_text("x"),
            "natural_width": 100, "natural_height": 100}
    doc = mod.new_document()
    gen = mod.IdGen("t", seed=1)
    n1 = mod.make_image_node(clip, gen)
    n2 = mod.make_image_node(clip, gen)
    assert n1["instance_id"] != n2["instance_id"]
    doc["blocks"] += [n1, n2]
    mod.register_content_copy(doc, n1)
    mod.register_content_copy(doc, n2)
    rec = doc["content_store"][clip["hash"]]
    assert rec["refcount"] == 2
    mod.delete_instance(doc, n1["instance_id"])
    rel = mod.release_content_copy(doc, n1)
    assert rel["refcount"] == 1 and rel["dropped"] is False
    assert doc["blocks"][0]["instance_id"] == n2["instance_id"]
    assert doc["blocks"][0]["src"].startswith("data:")


# ---------------------------------------------------------------- 5. 失败按占位替换

def test_fail_replace_scenario_size_drop_and_evidence():
    r = mod.rpi_fail_replace(1)
    assert r["fix_verified"] is True
    assert r["legacy"]["stuck_placeholders"] == 1
    assert r["legacy"]["doc_json_chars"] == 66027
    assert r["legacy"]["visible_content"] is False
    assert r["fixed"]["doc_json_chars_after"] == 515
    assert r["fixed"]["doc_json_chars_after"] < r["legacy"]["doc_json_chars"] * 0.05
    assert r["fixed"]["retry_available"] is True
    assert r["fixed"]["payload_moved_to_retry_queue"] is True
    assert all(c["ok"] for c in r["checks"])


def test_apply_upload_failure_strips_bulk_and_queues_payload():
    bulk = "data:image/png;base64," + "Q" * mod.BULK_PAYLOAD_CHARS
    doc = mod.new_document([mod.make_placeholder(
        upload_id="u1", instance_id="i1", payload=bulk)])
    queue = []
    before = mod.document_json_chars(doc)
    res = mod.apply_upload_failure(doc, "u1", error="网络超时", retry_queue=queue)
    after = mod.document_json_chars(doc)
    assert res["replaced"] is True
    assert doc["blocks"][0]["type"] == "upload_failed"
    assert "payload" not in doc["blocks"][0]
    assert after < before * 0.05 and after < 2000
    assert len(queue) == 1
    assert queue[0]["payload_chars"] == len(bulk) == 65558
    html = mod.render_document(doc)
    assert "网络超时" in html and "rpi-retry" in html and mod.RETRY_LABEL in html
    # 幂等 + 未知 id
    again = mod.apply_upload_failure(doc, "u1", retry_queue=queue)
    assert again["reason"] == "already-failed" and len(queue) == 1
    missing = mod.apply_upload_failure(doc, "nope")
    assert missing["replaced"] is False and missing["reason"] == "upload-not-found"


# ---------------------------------------------------------------- 6. 上传按结果回填

def test_upload_fill_scenario_in_place_backfill():
    r = mod.rpi_upload_fill(1)
    assert r["fix_verified"] is True
    assert r["fixed"]["block_ids"] == ["p-intro", "inst-ok-1"]
    assert r["fixed"]["filled_instance_id"] == "inst-ok-1"
    assert r["fixed"]["result_src"] == "https://cdn.example.com/rpi/shot-ok-2026.png"
    assert r["fixed"]["constrained_size"] == [720, 540]
    assert r["big_result_probe"]["size"] == [720, 432]
    assert r["legacy"]["block_ids"] == ["p-intro", "ph-up-ok-1", "img-append-legacy"]
    assert r["legacy"]["placeholder_left"] is True
    assert all(c["ok"] for c in r["checks"])


def test_apply_upload_result_idempotent_and_unknown():
    doc = mod.new_document([mod.make_placeholder(
        upload_id="u9", instance_id="i9", preview_src="data:image/png;base64,AA")])
    result = {"url": "https://cdn.example.com/x.png", "width": 1000, "height": 500,
             "hash": "h9"}
    res = mod.apply_upload_result(doc, "u9", result)
    assert res["filled"] is True
    node = doc["blocks"][0]
    assert node["type"] == "image" and node["id"] == "i9"
    assert node["src"] == result["url"] and (node["width"], node["height"]) == (720, 360)
    again = mod.apply_upload_result(doc, "u9", result)
    assert again["filled"] is False and again["reason"] == "already-filled"
    assert len(doc["blocks"]) == 1
    missing = mod.apply_upload_result(doc, "ghost", result)
    assert missing["filled"] is False and missing["reason"] == "upload-not-found"


def test_fail_retry_success_closed_loop():
    doc = mod.new_document([mod.make_placeholder(
        upload_id="u-r", instance_id="inst-r")])
    assert mod.apply_upload_failure(doc, "u-r", error="boom")["replaced"] is True
    rt = mod.retry_failed_slot(doc, "u-r", "u-r2")
    assert rt["retried"] is True and doc["blocks"][0]["type"] == "placeholder"
    rf = mod.apply_upload_result(doc, "u-r2", {
        "url": "https://cdn.example.com/r.png", "width": 800, "height": 600})
    assert rf["filled"] is True
    assert doc["blocks"][0]["instance_id"] == "inst-r"
    html = mod.render_document(doc)
    assert "rpi-upload-failed" not in html and "rpi-placeholder" not in html
    assert "r.png" in html


# ---------------------------------------------------------------- 生命周期流水线

def test_load_demo_bundle_and_json_file(tmp_path):
    ld = mod.load_richpaste(1)
    assert ld["ok"] is True and ld["loaded"] is True
    assert ld["source"] == "builtin-demo"
    assert ld["event_count"] == 17 and len(ld["files"]) == 6
    assert all(ld["config"][k] for k in (
        "size_constrain", "caret_after_insert", "emptyline_structural_clean",
        "independent_instance_copy", "failure_placeholder_replace",
        "upload_result_backfill"))

    feed = tmp_path / "bundle.json"
    feed.write_text(json.dumps({
        "container": {"width": 600},
        "events": [{"op": "init"}, {"op": "type", "text": "hi"}]},
        ensure_ascii=False), encoding="utf-8")
    loaded = mod.load_richpaste({"path": str(feed)})
    assert loaded["ok"] is True and loaded["source"] == str(feed)
    assert loaded["event_count"] == 2 and loaded["container"]["width"] == 600

    missing = mod.load_richpaste({"path": str(tmp_path / "nope.json")})
    assert missing["ok"] is False and isinstance(missing["error"], str)


def test_build_pipeline_all_six_requirements():
    b = mod.build_richpaste(1)
    assert b["ok"] is True and b["pipeline_ok"] is True
    assert b["all_requirements_met"] is True
    assert b["summary"]["requirements_met"] == 6
    assert b["summary"]["requirements_total"] == 6
    assert b["summary"]["canonical_events"] == 17
    assert b["summary"]["canonical_transitions"] == 17
    assert all(c["met"] for c in b["canonical_checks"])
    assert {r["id"] for r in b["requirements"]} == set(mod.REQUIREMENT_IDS)


def test_render_canonical_html_contains_all_fixes():
    r = mod.render_richpaste(1)
    assert r["ok"] is True
    assert r["block_count"] == 3 and r["image_count"] == 3
    assert r["placeholder_blocks"] == 0 and r["upload_failed_blocks"] == 0
    html = r["html"]
    assert "max-width: 100%" in html
    assert 'width="720" height="480"' in html or 'width="720"' in html
    assert "https://cdn.example.com/rpi/shot-ok-2026.png" in html
    assert "https://cdn.example.com/rpi/retry-ok.png" in html
    # 被删除的第一处实例不出现在终态渲染中
    assert "inst-wide-1" not in html
    assert 'data-instance-id="inst-wide-2"' in html


def test_render_failure_block_markup():
    doc = mod.new_document([{
        "type": "upload_failed", "id": "fail-uf", "upload_id": "uf",
        "message": "上传失败", "retry_label": "重试", "retryable": True}])
    r = mod.render_richpaste({"doc": doc})
    assert "rpi-upload-failed" in r["html"] and "重试" in r["html"]
    assert r["upload_failed_blocks"] == 1


def test_validate_canonical_and_bad_probes():
    v = mod.validate_richpaste(1)
    assert v["ok"] is True and v["valid_document"] is True
    assert v["bad_probe_count"] == 5 and v["bad_documents_rejected"] is True
    codes = {p["name"]: p["error_codes"] for p in v["bad_probes"]}
    assert "image-missing-src" in codes["image-missing-src"]
    assert "image-overflows-container" in codes["image-overflows-container"]
    assert "duplicate-instance-id" in codes["duplicate-instance-id"]
    assert "stuck-placeholder-with-bulk-payload" in codes[
        "stuck-placeholder-with-bulk-payload"]
    assert "failed-placeholder-not-replaced" in codes[
        "failed-placeholder-not-replaced"]
    bad = mod.validate_richpaste({"doc": {"blocks": "not-a-list"}})
    assert bad["ok"] is False and bad["errors"]


def test_metrics_counters_consistent():
    m = mod.metrics_richpaste(1)
    assert m["ok"] is True and m["all_requirements_met"] is True
    assert m["requirements_met"] == 6 and m["requirements_total"] == 6
    c = m["counters"]
    assert c["size_wide_fixed"] == [720, 480]
    assert c["size_tall_fixed"] == [168, 560]
    assert c["size_small_fixed"] == [120, 90]
    assert c["size_legacy_wide_overflow_x"] == 2280
    assert c["emptyline_fixed_removed_line"] == "p-host"
    assert c["emptyline_collapse_removed"] == 2
    assert c["instance_legacy_nodes_after_delete"] == 0
    assert c["instance_fixed_remaining_after_delete"] == 2
    assert c["fail_legacy_doc_chars"] == 66027
    assert c["fail_fixed_doc_chars_after"] == 515
    assert c["upload_filled_constrained_size"] == [720, 540]
    assert c["replay_events_applied"] == 17
    assert c["replay_caret_moved_after_insert"] == 3
    assert c["replay_empty_lines_removed"] == 1
    assert c["replay_text_runs_merged"] == 1
    assert c["replay_uploads_filled"] == 2
    assert c["replay_uploads_failed_replaced"] == 1
    assert c["replay_instance_deleted"] == 1


def test_audit_nine_stages_all_ok():
    a = mod.audit_richpaste(1)
    assert a["ok"] is True and a["passed"] is True
    assert a["stage_count"] == 9 and a["violations"] == []
    assert [e["stage"] for e in a["events"]] == [
        "load", "build", "size-constrain", "caret-after", "emptyline-clean",
        "instance-copy", "fail-replace", "upload-fill", "canonical_replay"]
    assert all(e["status"] == "ok" for e in a["events"])


def test_fallback_garbage_battery_and_error_state():
    f = mod.fallback_richpaste(1)
    assert f["ok"] is True
    assert f["all_safe"] is True and f["all_errors_structured"] is True
    assert f["probes_ok"] == f["probes_total"] == 17
    assert f["raised_probes"] == [] and f["unsafe_probes"] == []
    e = mod.fallback_richpaste({"error": "网络断了"})
    assert e["ok"] is True
    assert e["fallback_state"]["user_can_retry"] is True
    assert e["fallback_state"]["retry_button"] == "重试"
    assert e["structured_error"]["recoverable"] is True


def test_determinism_hashes_identical_and_stable_across_calls():
    d = mod.determinism_richpaste(1)
    assert d["ok"] is True and d["deterministic"] is True
    assert d["hashes"][0] == d["hashes"][1] and len(d["hash"]) == 64
    assert mod.determinism_richpaste(1)["hash"] == d["hash"]


def test_replay_canonical_and_custom_script():
    rp = mod.replay_richpaste(1)
    assert rp["ok"] is True
    assert rp["events"] == 17 and rp["transitions"] == 17
    assert rp["canonical"] is True and rp["all_requirements_met"] is True
    assert rp["final"]["block_ids"] == ["p-intro", "inst-fail-1", "inst-ok-1"]
    assert rp["final"]["image_instances"] == ["inst-wide-2", "inst-fail-1", "inst-ok-1"]
    assert len(rp["transition_records"]) == rp["events"]
    assert all(t["ok"] for t in rp["transition_records"])

    custom = [{"op": "init"}, {"op": "type", "text": "hello"}]
    cr = mod.replay_richpaste(custom)
    assert cr["events"] == 2 and cr["transitions"] == 2
    assert "hello" in cr["rendered"]
    junk = mod.replay_richpaste([{"type": "weird"}, "junk", None, 123])
    assert junk["events"] == 4 and junk["transitions"] == 4
    assert any(not t["ok"] for t in junk["transition_records"])


# ---------------------------------------------------------------- 引擎直接不变量

def test_controller_unknown_op_recorded_without_raising():
    editor = mod.RichPasteEditor()
    rec = editor.apply({"op": "does-not-exist"}, seq=1)
    assert rec["ok"] is False and rec["error"] == "unknown-op"
    assert editor.counters["events_applied"] == 0


def test_canonical_events_are_json_serializable_and_deterministic():
    payload = json.dumps(mod.CANONICAL_EVENTS, sort_keys=True, ensure_ascii=False)
    again = json.dumps(mod.build_canonical_events(), sort_keys=True, ensure_ascii=False)
    assert payload == again
    assert len(mod.CANONICAL_EVENTS) == 17


def test_safe_entry_wraps_unexpected_errors():
    @mod._safe_entry
    def boom(*args, **kwargs):
        raise RuntimeError("x")

    r = boom(1)
    assert r["ok"] is False and "RuntimeError: x" in r["error"]
