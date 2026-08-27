"""회귀 테스트 — 발행기(legal-daily-publish.py) / 오케스트레이터(orchestrator.py) 배포 스테이징.

배경(재현된 실패):
  scripts/legal-daily-publish.py 와 pipeline/legal_resources/orchestrator.py 는 모두
  iCloud 경로(public_site/legal_insight/dist)에 빌드한 뒤 shutil.copytree 로 고정된
  /tmp 경로에 복사해 그 복사본을 배포했다. iCloud DIST 안에 남은 충돌 디렉터리
  (예: 'dist/post 2/95')가 있으면 shutil.copytree/os.scandir 가 멈추거나
  'Errno 11 Resource deadlock avoided' 로 실패해, 워치독이 900초 재시도 끝에
  발행 행을 scheduled 로 되돌리는 무음 실패가 반복됐다.

수정: 두 호출자 모두 iCloud DIST 를 전혀 읽지 않는다 — 매 실행마다 고유한
비-iCloud 임시 디렉터리(tempfile.mkdtemp)에 builder.py 를 '--output <stage>' 로
직접 빌드하고, 그 stage 를 그대로 배포한 뒤 성공/실패 관계없이 정리한다.

이 테스트는:
  - 충돌 서브디렉터리를 포함한 '읽기 불가' 가짜 DIST 트리를 만들어 두고
  - 두 호출자 모두 그 가짜 DIST 를 절대 건드리지 않음(os.scandir 호출 0회,
    shutil.copytree 호출 0회)을 증명하고
  - builder 서브프로세스에 별도의 고유 임시 --output 경로가 전달되고
  - 배포가 그 생성된 stage 를 그대로 사용하며
  - 성공/실패 어느 경우에도 stage 가 정리되고
  - 실패 시 기존 롤백/알림 동작이 보존되며
  - 동시 호출이 서로 다른(고유) 임시 디렉터리를 쓰는지(고정 경로 공유 없음)
를 확인한다. 실제 iCloud DIST(레포의 public_site/legal_insight/dist)는 전혀
읽거나 쓰지 않는다 — 전부 tempfile 기반의 별도 경로에서만 동작한다.
"""

from __future__ import annotations

import importlib.util
import os
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from pipeline.legal_resources import orchestrator as orch  # noqa: E402


def _load_publish_module():
    spec = importlib.util.spec_from_file_location(
        "legal_daily_publish", ROOT / "scripts" / "legal-daily-publish.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


publish = _load_publish_module()


def _make_fake_poisoned_dist(base: Path) -> Path:
    """iCloud 에서 재현된 것과 같은 형태의 '충돌·읽기불가' 가짜 DIST 트리를 만든다.

    실제 레포의 public_site/legal_insight/dist 는 절대 건드리지 않는다 — 이 함수는
    tmp 경로에만 트리를 만든다.
    """
    fake_dist = base / "dist"
    conflict_dir = fake_dist / "post 2" / "95"
    conflict_dir.mkdir(parents=True)
    (conflict_dir / "index.html").write_text("stale", encoding="utf-8")
    # 읽기 권한 제거 — scandir/copytree 가 건드리면 즉시 PermissionError 로 드러나게 한다
    # (실제 iCloud 데드락은 재현 불가하지만, '절대 접근하지 않는다'는 동일한 계약을 증명한다).
    os.chmod(conflict_dir, 0o000)
    return fake_dist


def _restore_perms_and_remove(path: Path) -> None:
    for root, dirs, _files in os.walk(path):
        for d in dirs:
            os.chmod(Path(root) / d, 0o755)
    os.chmod(path, 0o755)
    shutil.rmtree(path, ignore_errors=True)


class _ScandirGuard:
    """os.scandir 호출을 감시해 poisoned 경로 아래로는 절대 들어가지 않았음을 증명."""

    def __init__(self):
        self.real_scandir = os.scandir
        self.calls = []

    def __call__(self, path="."):
        self.calls.append(str(path))
        return self.real_scandir(path)

    def touched(self, forbidden: Path) -> bool:
        forbidden_s = str(forbidden)
        return any(c == forbidden_s or c.startswith(forbidden_s + os.sep) for c in self.calls)


class PublishDeployStagingTests(unittest.TestCase):
    """legal-daily-publish.py — curated_posts 발행 1편의 빌드+배포 스테이징."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        tmpdir = Path(self._tmp.name)

        self.poisoned_dist = _make_fake_poisoned_dist(tmpdir)
        self.addCleanup(_restore_perms_and_remove, self.poisoned_dist)

        self.db_path = tmpdir / "legal_news.db"
        with sqlite3.connect(self.db_path) as c:
            c.executescript(
                """
                CREATE TABLE curated_posts (
                    id INTEGER PRIMARY KEY,
                    title TEXT, format TEXT, thumbnail_url TEXT, image_prompts TEXT,
                    status TEXT, published_at TEXT
                );
                """
            )

        self._patches = [
            mock.patch.object(publish, "DB_PATH", self.db_path),
            mock.patch.object(publish, "load_env_files", lambda: None),
            mock.patch.object(publish, "notify", lambda *a, **k: None),
        ]
        for p in self._patches:
            p.start()
            self.addCleanup(p.stop)

        self.scandir_guard = _ScandirGuard()
        sd_patch = mock.patch("os.scandir", self.scandir_guard)
        sd_patch.start()
        self.addCleanup(sd_patch.stop)

        self.copytree_patch = mock.patch("shutil.copytree")
        self.copytree_mock = self.copytree_patch.start()
        self.addCleanup(self.copytree_patch.stop)

    def _insert_scheduled(self, cid: int, title: str = "제목") -> None:
        with sqlite3.connect(self.db_path) as c:
            c.execute(
                "INSERT INTO curated_posts(id,title,format,thumbnail_url,image_prompts,status,published_at) "
                "VALUES (?,?,?,?,?, 'scheduled', NULL)",
                (cid, title, "news", "https://example.com/thumb.png", None),
            )
            c.commit()

    def _status(self, cid: int) -> str:
        with sqlite3.connect(self.db_path) as c:
            return c.execute(
                "SELECT status FROM curated_posts WHERE id=?", (cid,)
            ).fetchone()[0]

    def _run_main_with_fake_subprocess(self, build_rc: int, deploy_rc: int, argv=None):
        """subprocess.run 을 가로채 builder/wrangler 호출 인자를 기록한다."""
        calls = {"builder_output": None, "deploy_stage": None, "stage_existed_at_deploy": None}

        def fake_run(args, **kwargs):
            args = list(args)
            if args[0] == sys.executable and str(publish.BUILDER) in args:
                idx = args.index("--output")
                stage = Path(args[idx + 1])
                calls["builder_output"] = stage
                # builder 가 실제로 실행됐다면 stage 는 이미 mkdtemp 로 존재해야 한다
                assert stage.exists(), "stage dir must exist before builder invocation"
                return subprocess.CompletedProcess(args, build_rc, stdout="", stderr="build failed" if build_rc else "")
            if str(publish.WRANGLER) in args:
                stage = Path(args[3])
                calls["deploy_stage"] = stage
                calls["stage_existed_at_deploy"] = stage.exists()
                return subprocess.CompletedProcess(args, deploy_rc, stdout="", stderr="deploy failed" if deploy_rc else "")
            raise AssertionError(f"unexpected subprocess.run call: {args}")

        with mock.patch("subprocess.run", side_effect=fake_run), \
             mock.patch.object(sys, "argv", ["legal-daily-publish.py"] + list(argv or [])):
            try:
                publish.main()
                exited = None
            except SystemExit as e:
                exited = e
        return calls, exited

    def test_success_path_uses_unique_temp_stage_never_touches_poisoned_dist(self):
        self._insert_scheduled(1)
        calls, exited = self._run_main_with_fake_subprocess(build_rc=0, deploy_rc=0)

        self.assertIsNone(exited)
        self.assertIsNotNone(calls["builder_output"])
        self.assertIsNotNone(calls["deploy_stage"])
        # 배포는 builder 가 만든 바로 그 stage 를 그대로 쓴다
        self.assertEqual(calls["builder_output"], calls["deploy_stage"])
        self.assertTrue(calls["stage_existed_at_deploy"])
        # poisoned(iCloud 흉내) DIST 는 전혀 건드리지 않았다
        self.copytree_mock.assert_not_called()
        self.assertFalse(self.scandir_guard.touched(self.poisoned_dist))
        # stage 는 발행 종료 후 정리된다
        self.assertFalse(calls["builder_output"].exists())
        self.assertEqual(self._status(1), "published")

    def test_build_failure_rolls_back_and_cleans_stage(self):
        self._insert_scheduled(2)
        calls, exited = self._run_main_with_fake_subprocess(build_rc=1, deploy_rc=0)

        self.assertIsNotNone(exited)
        self.assertNotEqual(exited.code, 0)
        self.assertEqual(self._status(2), "scheduled")  # 롤백 보존
        self.copytree_mock.assert_not_called()
        self.assertFalse(self.scandir_guard.touched(self.poisoned_dist))
        self.assertIsNotNone(calls["builder_output"])
        self.assertFalse(calls["builder_output"].exists())  # 실패해도 stage 정리

    def test_deploy_failure_rolls_back_and_cleans_stage(self):
        self._insert_scheduled(3)
        calls, exited = self._run_main_with_fake_subprocess(build_rc=0, deploy_rc=1)

        self.assertIsNotNone(exited)
        self.assertNotEqual(exited.code, 0)
        self.assertEqual(self._status(3), "scheduled")  # 롤백 보존
        self.copytree_mock.assert_not_called()
        self.assertFalse(self.scandir_guard.touched(self.poisoned_dist))
        self.assertFalse(calls["deploy_stage"].exists())  # 실패해도 stage 정리

    def test_sequential_runs_use_distinct_stage_paths(self):
        self._insert_scheduled(4, "글 A")
        calls_a, exited_a = self._run_main_with_fake_subprocess(build_rc=0, deploy_rc=0)
        self._insert_scheduled(5, "글 B")
        # curated #4 was already published "today" in this DB — --force bypasses the
        # once-a-day idempotency skip so the second run actually reaches build+deploy
        # (without --force this would silently no-op and the distinctness check below
        # would be vacuous).
        calls_b, exited_b = self._run_main_with_fake_subprocess(build_rc=0, deploy_rc=0, argv=["--force"])

        self.assertIsNone(exited_a)
        self.assertIsNone(exited_b)
        self.assertIsNotNone(calls_a["builder_output"])
        self.assertIsNotNone(calls_b["builder_output"])
        self.assertNotEqual(calls_a["builder_output"], calls_b["builder_output"])
        # 옛 고정 경로 회귀 방지
        self.assertNotEqual(str(calls_a["builder_output"]), "/tmp/legal-insight-dist")
        self.assertNotEqual(str(calls_b["builder_output"]), "/tmp/legal-insight-dist")

    def test_no_dist_attribute_and_source_has_no_dist_copytree_step(self):
        """DIST 상수 자체를 제거했는지(정적 회귀 가드) + copytree 호출부가 소스에 없는지."""
        self.assertFalse(hasattr(publish, "DIST"))
        src = (ROOT / "scripts" / "legal-daily-publish.py").read_text(encoding="utf-8")
        self.assertNotIn("shutil.copytree(DIST", src)


class OrchestratorDeployStagingTests(unittest.TestCase):
    """pipeline/legal_resources/orchestrator.py — rebuild_and_deploy() 스테이징."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        tmpdir = Path(self._tmp.name)

        self.poisoned_dist = _make_fake_poisoned_dist(tmpdir)
        self.addCleanup(_restore_perms_and_remove, self.poisoned_dist)

        fake_wrangler = tmpdir / "fake-wrangler"
        fake_wrangler.write_text("#!/bin/sh\n", encoding="utf-8")
        fake_wrangler.chmod(0o755)

        self._patches = [
            mock.patch.object(orch.config, "DIST", self.poisoned_dist),
            mock.patch.object(orch, "WRANGLER", fake_wrangler),
            mock.patch.object(orch, "notify", lambda *a, **k: None),
        ]
        for p in self._patches:
            p.start()
            self.addCleanup(p.stop)

        self.scandir_guard = _ScandirGuard()
        sd_patch = mock.patch("os.scandir", self.scandir_guard)
        sd_patch.start()
        self.addCleanup(sd_patch.stop)

        self.copytree_patch = mock.patch("shutil.copytree")
        self.copytree_mock = self.copytree_patch.start()
        self.addCleanup(self.copytree_patch.stop)
        self.fake_wrangler = fake_wrangler

    def _fake_run_factory(self, build_rc: int, deploy_rc: int, stage_bucket: list):
        def fake_run(args, **kwargs):
            args = list(args)
            if args[0] == sys.executable and str(orch.config.BUILDER) in args:
                idx = args.index("--output")
                stage = Path(args[idx + 1])
                stage_bucket.append(("build", stage))
                assert stage.exists()
                return subprocess.CompletedProcess(args, build_rc, stdout="", stderr="fail" if build_rc else "")
            if str(self.fake_wrangler) in args:
                stage = Path(args[3])
                stage_bucket.append(("deploy", stage))
                return subprocess.CompletedProcess(args, deploy_rc, stdout="", stderr="fail" if deploy_rc else "")
            raise AssertionError(f"unexpected subprocess.run call: {args}")

        return fake_run

    def test_success_builds_to_unique_stage_and_never_touches_poisoned_dist(self):
        stage_bucket = []
        with mock.patch("subprocess.run", side_effect=self._fake_run_factory(0, 0, stage_bucket)):
            ok = orch.rebuild_and_deploy(deploy=True)

        self.assertTrue(ok)
        kinds = dict(stage_bucket)
        self.assertEqual(kinds["build"], kinds["deploy"])
        self.copytree_mock.assert_not_called()
        self.assertFalse(self.scandir_guard.touched(self.poisoned_dist))
        self.assertFalse(kinds["build"].exists())  # cleaned up

    def test_build_failure_returns_false_and_cleans_stage_without_touching_dist(self):
        stage_bucket = []
        with mock.patch("subprocess.run", side_effect=self._fake_run_factory(1, 0, stage_bucket)):
            ok = orch.rebuild_and_deploy(deploy=True)

        self.assertFalse(ok)
        self.copytree_mock.assert_not_called()
        self.assertFalse(self.scandir_guard.touched(self.poisoned_dist))
        stage = dict(stage_bucket)["build"]
        self.assertFalse(stage.exists())

    def test_deploy_failure_returns_false_and_cleans_stage(self):
        stage_bucket = []
        with mock.patch("subprocess.run", side_effect=self._fake_run_factory(0, 1, stage_bucket)):
            ok = orch.rebuild_and_deploy(deploy=True)

        self.assertFalse(ok)
        stage = dict(stage_bucket)["deploy"]
        self.assertFalse(stage.exists())
        self.copytree_mock.assert_not_called()

    def test_concurrent_invocations_get_distinct_stage_dirs(self):
        """동시 호출이 고정된 /tmp 경로를 공유하지 않는지 — 실제 스레드로 검증."""
        results = []
        lock = threading.Lock()

        def fake_run(args, **kwargs):
            args = list(args)
            if args[0] == sys.executable and str(orch.config.BUILDER) in args:
                idx = args.index("--output")
                stage = Path(args[idx + 1])
                with lock:
                    results.append(stage)
                assert stage.exists()
                return subprocess.CompletedProcess(args, 0, stdout="", stderr="")
            if str(self.fake_wrangler) in args:
                return subprocess.CompletedProcess(args, 0, stdout="", stderr="")
            raise AssertionError(f"unexpected subprocess.run call: {args}")

        errors = []

        def worker():
            try:
                with mock.patch("subprocess.run", side_effect=fake_run):
                    ok = orch.rebuild_and_deploy(deploy=True)
                    if not ok:
                        errors.append("rebuild_and_deploy returned False")
            except Exception as e:  # pragma: no cover - surfaced via assertion below
                errors.append(repr(e))

        threads = [threading.Thread(target=worker) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)

        self.assertEqual(errors, [])
        self.assertEqual(len(results), 4)
        self.assertEqual(len(set(str(r) for r in results)), 4, f"stage paths collided: {results}")
        for r in results:
            self.assertFalse(r.exists())  # 모두 정리됨
        self.copytree_mock.assert_not_called()
        self.assertFalse(self.scandir_guard.touched(self.poisoned_dist))

    def test_no_dist_copytree_step_left_in_source(self):
        src = (ROOT / "pipeline" / "legal_resources" / "orchestrator.py").read_text(encoding="utf-8")
        self.assertNotIn("shutil.copytree(config.DIST", src)


if __name__ == "__main__":
    unittest.main()
