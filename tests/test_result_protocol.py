"""하위 단계가 전달한 실행 결과를 부모가 올바르게 검증하고 해석하는지 확인한다."""
import json
import os
import subprocess
from pathlib import Path
from unittest.mock import patch

from fixtures import IsolatedDBTest
from core import pipeline_result as pr
import run_pipeline as rp


class ResultProtocolTests(IsolatedDBTest):

    def test_protocol(self):
            result = pr.create_result('check')
            result.status = pr.RunStatus.SUCCESS
            result.counts['x'] = pr.WorkCounts(1,1,0,0,0)
            self.assertEqual(pr.publish_result(result),0)
            self.assertEqual(pr.read_result(self.file,'test','check',0),result)
            for kwargs in [dict(expected_step='other'), dict(expected_exit_code=False),
                           dict(expected_run_id='old'), dict(expected_exit_code=3)]:
                with self.assertRaises(ValueError):
                    pr.read_result(self.file, **kwargs)
            for data in [dict(status='NO_WORK'),dict(counts={}),dict(exit_code=False),
                         dict(errors=[{}]), dict(status='SKIPPED'),dict(committed=1),
                         dict(counts={'x':{}}),dict(business_results={'n':float('nan')})]:
                self.file.write_text(json.dumps({**result.to_dict(), **data}))
                with self.assertRaises(ValueError):
                    pr.read_result(self.file)
            self.file.write_text('{"status":"FAILED","status":"SUCCESS"}')
            with self.assertRaises(ValueError):
                pr.read_result(self.file)
            with patch.dict(os.environ,clear=True):
                self.assertTrue(pr.create_result('standalone').run_id)
                self.assertEqual(pr.publish_result(result),0)

    def test_atomic_result_write(self):
            result = pr.create_result('sample')
            result.status = pr.RunStatus.NO_WORK
            result.counts['event'] = pr.WorkCounts(0,0,0,0,0)
            pr.publish_result(result)
            before = self.file.read_bytes()
            with patch('os.replace',side_effect=OSError):
                with self.assertRaises(OSError):
                    pr.publish_result(result)
            self.assertEqual(before,self.file.read_bytes())
            self.assertFalse(list(self.root.glob('*.tmp')))
            for state in (pr.RunStatus.SKIPPED,pr.RunStatus.SUCCESS,pr.RunStatus.NO_WORK):
                result.status = state
                result.counts['event'] = pr.WorkCounts()
                with self.assertRaises(ValueError):
                    result.to_dict()

    def test_child_utf8_environment(self):
        """부모의 인코딩 설정과 관계없이 자식은 UTF-8을 사용한다."""

        def child(args, *, env, cwd, **kwargs):
            self.assertEqual(env["PYTHONUTF8"], "1")
            self.assertEqual(env["PYTHONIOENCODING"], "utf-8")

            result = pr.StepResult(
                env["PIPELINE_RUN_ID"],
                "collect_arabic",
                pr.RunStatus.SUCCESS,
                committed=True,
                counts={"article": pr.WorkCounts(1, 1, 0, 0, 0)},
            )

            pr.write_result(
                Path(env["PIPELINE_RESULT_PATH"]),
                result,
            )

            return subprocess.CompletedProcess(args, 0)

        with (
            patch.dict(os.environ, {
                "PYTHONUTF8": "0",
                "PYTHONIOENCODING": "cp949",
            }),
            patch.object(subprocess, "run", side_effect=child) as launch,
        ):
            result = rp.run_step(
                "collect_arabic",
                ["-m", "collectors.rss_collect"],
                {"article"},
                "test",
                self.root,
            )

            launch.assert_called_once()
            self.assertEqual(result.status, pr.RunStatus.SUCCESS)
            self.assertEqual(os.environ["PYTHONIOENCODING"], "cp949")

    def test_parent_protocol(self):
        for case in (
            "absent", "invalid", "old", "exit",
            "timeout", "wrong_step", "bad_unit",
            "missing_commit",
        ):
            with self.subTest(case=case):

                def child(args, *, env, cwd, **kwargs):
                    path = Path(
                        env["PIPELINE_RESULT_PATH"]
                    )
                    run_id = env["PIPELINE_RUN_ID"]

                    if case == "timeout":
                        raise subprocess.TimeoutExpired(
                            args, 1
                        )

                    if case == "invalid":
                        path.write_text("{")

                    elif case != "absent":
                        result = pr.StepResult(
                            "old" if case == "old" else run_id,
                            "other" if case == "wrong_step"
                            else "collect_arabic",
                            pr.RunStatus.SUCCESS,
                            committed=case != "missing_commit",
                        )

                        unit = (
                            "bad" if case == "bad_unit"
                            else "article"
                        )

                        result.counts[unit] = (
                            pr.WorkCounts(1, 1, 0, 0, 0)
                        )

                        pr.write_result(path, result)

                    return subprocess.CompletedProcess(
                        args, 1 if case == "exit" else 0
                    )

                with patch.object(
                    subprocess, "run", side_effect=child
                ):
                    with self.assertRaises((
                        ValueError,
                        OSError,
                        subprocess.TimeoutExpired,
                    )):
                        rp.run_step(
                            "collect_arabic",
                            ["-m", "collectors.rss_collect"],
                            {"article"},
                            "test",
                            self.root,
                        )
