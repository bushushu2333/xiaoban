"""Offline checks for plan selection, operator cancellation, and replay policy."""
import asyncio
import pathlib
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'app'))
from brain import Brain, EndTurn, Unavailable, route_pool

SAMPLE_CFG = {
    'plans': ['bigmodel-api', 'bigmodel-api-2', 'kimi'],
    'api': [['deepseek', 'https://api.deepseek.com/v1', 'deepseek-chat']],
}


class PlanPolicy(unittest.IsolatedAsyncioTestCase):
    def test_no_metered_fallback(self):
        self.assertEqual(route_pool(SAMPLE_CFG, True), SAMPLE_CFG['plans'] + SAMPLE_CFG['api'])
        self.assertEqual(route_pool(SAMPLE_CFG, False), ['bigmodel-api', 'bigmodel-api-2'])
        self.assertEqual(route_pool({'plans': ['kimi']}, False), [])

    async def test_timeout_no_blacklist(self):
        brain = Brain()
        attempts = []

        async def run(name):
            attempts.append(name)
            if len(attempts) == 1:
                async with asyncio.timeout(0):
                    await asyncio.sleep(0)
            return name

        with patch('brain.config', return_value=SAMPLE_CFG):
            self.assertEqual(await brain.routes(run, interactive=False), 'bigmodel-api-2')
        self.assertEqual(attempts, ['bigmodel-api', 'bigmodel-api-2'])
        self.assertEqual(brain.blocked, {})

    async def test_no_replay(self):
        brain = Brain()
        seen = []

        async def run(name):
            seen.append(name)
            raise Unavailable()

        with patch('brain.config', return_value=SAMPLE_CFG):
            with self.assertRaises(Unavailable):
                await brain.routes(run, can_retry=lambda: False)
        self.assertEqual(seen, ['bigmodel-api'])

    async def test_give_way(self):
        brain = Brain()
        brain.idle.clear()
        seen = []

        async def run(name):
            seen.append(name)
            raise EndTurn()

        with patch('brain.config', return_value=SAMPLE_CFG):
            waiting = asyncio.create_task(brain.routes(run, interactive=False))
            await asyncio.sleep(0)
            self.assertEqual(seen, [])
            brain.idle.set()
            with self.assertRaises(EndTurn):
                await waiting
        self.assertEqual(seen, ['bigmodel-api'])


if __name__ == '__main__':
    unittest.main()
