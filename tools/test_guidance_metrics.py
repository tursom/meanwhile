"""Synthetic Pi RPC events only. No credentials or inference required."""

import json
import unittest

from tools.guidance_metrics import MessageMeter, summary


def sample(meter, passed=True, planned=1):
    meter.finish(passed, int(passed))
    meter.row['accepted'] = passed and planned > 0
    return dict(passed=passed, planned_turns=planned, host_calls=1, messages=[meter.row])


def end(key='id', price=.02, stop='stop'):
    usage = dict(input=80, output=10, reasoning=4, cacheRead=45, cacheWrite=5,
                 totalTokens=140, cost={'total': price})
    message = dict(role='assistant', stopReason=stop, responseId=key, usage=usage,
                   model='demo', content=[dict(type='text', text='PRIVATE')])
    return dict(type='message_end', message=message)


class Metrics(unittest.TestCase):
    def test_count_final_usage_once_without_content(self):
        now = 2
        meter = MessageMeter(0, clock=lambda: now)
        now += .1
        meter.event(dict(type='message_update', assistantMessageEvent=dict(type='toolcall_start'),
                         usage=end()['message']['usage']))
        meter.event(dict(type='message_end', message={'role': 'toolResult'}))
        meter.event(end('PRIVATE'))
        meter.event(end('PRIVATE'))
        meter.event(dict(type='turn_end', message=end()['message']))
        meter.event(dict(type='agent_end', messages=[end()['message']]))
        now += .2
        case = sample(meter)
        result = summary([case])
        self.assertNotIn('PRIVATE', json.dumps(case))
        self.assertEqual(meter.row['first_output_ms'], 100)
        self.assertEqual(result['visible_p50_ms'], 300)
        self.assertEqual(result['observed_attempts'], 1)
        self.assertEqual(result['tokens']['output'], 10)
        self.assertEqual(result['tokens']['totalTokens'], 140)
        self.assertEqual(result['tokens']['cacheRead'], 45)
        self.assertEqual(result['single_inference_rate'], 1)

    def test_failed_cases_and_retries_charge_against_success(self):
        first, second = MessageMeter(0), MessageMeter(0)
        first.event(end(stop='error'))
        second.event(end(stop='error'))
        second.event(dict(type='auto_retry_start', errorMessage='PRIVATE'))
        second.event(end('new', .04))
        result = summary([sample(first, False), sample(second)])
        self.assertEqual(result['observed_attempts'], 3)
        self.assertEqual(result['retries'], 1)
        self.assertEqual(result['effective_turns'], 1)
        self.assertEqual(result['single_inference_rate'], 0)
        self.assertAlmostEqual(result['usd_per_effective_turn'], .08)

    def test_missing_cost_is_not_free(self):
        for price in (None, 0, -1, float('nan'), float('inf'), True, '0.02'):
            with self.subTest(price=price):
                meter = MessageMeter(0)
                meter.event(end())
                meter.event(end('other', price))
                result = summary([sample(meter)])
                self.assertEqual(result['cost_status'], 'unknown')
                self.assertEqual(result['known_usd'], .02)
                self.assertEqual(result['priced_attempts'], 1)
                self.assertIsNone(result['usd_per_effective_turn'])

    def test_incomplete_usage(self):
        for extra in (dict(type='compaction_start'), dict(type='auto_retry_start'),
                      dict(type='message_start', message={'role': 'assistant'})):
            meter = MessageMeter(0)
            meter.event(end())
            meter.event(extra)
            result = summary([sample(meter)])
            self.assertEqual(result['cost_status'], 'unknown')
            self.assertEqual(result['token_samples']['input'], 1)
            self.assertEqual(result['single_inference_turns'], 0)

    def test_no_denominator(self):
        for passed, planned in ((False, 1), (True, 0)):
            meter = MessageMeter(0)
            meter.event(end())
            result = summary([sample(meter, passed, planned)])
            self.assertIsNone(result['usd_per_effective_turn'])
            self.assertEqual(result['usd_per_passed_case'], .02 if passed else None)
            self.assertEqual(result['cost_status'], 'estimated')
