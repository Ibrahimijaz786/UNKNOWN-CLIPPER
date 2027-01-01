"""Guard for the Clips v3.1 pool fix: AI batches run on ThreadPoolExecutor workers,
which do not inherit contextvars, so the job's account must be bound explicitly
(ctx.bind) or ai.ready() is False and every batch fails 'not set up'."""
import unittest
from concurrent.futures import ThreadPoolExecutor

from studio import ctx


class TestCtxPools(unittest.TestCase):
    def test_bound_worker_keeps_user(self):
        def who(_):
            return ctx.uid_or_none()

        with ctx.as_user("u_test_pools"):
            with ThreadPoolExecutor(max_workers=2) as pool:
                got = list(pool.map(ctx.bind(who), [1, 2]))
        self.assertEqual(got, ["u_test_pools", "u_test_pools"])

    def test_bound_worker_runs_the_function(self):
        def double(x):
            return x * 2

        with ctx.as_user("u_test_pools"):
            with ThreadPoolExecutor(max_workers=2) as pool:
                got = list(pool.map(ctx.bind(double), [21, 2]))
        self.assertEqual(got, [42, 4])


if __name__ == "__main__":
    unittest.main()
