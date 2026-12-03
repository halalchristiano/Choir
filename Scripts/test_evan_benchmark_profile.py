import unittest
from benchmark_evan import summarize_segments


class BenchmarkProfileTests(unittest.TestCase):
    def test_cached_original_metrics_do_not_count_as_fresh_inference(self):
        engine = dict(completed=True, audio_seconds=10, compute_seconds=2,
            generator_seconds=1.8, decoder_seconds=.5, non_decoder_generator_seconds=1.3,
            pcm_seconds=.1, close_seconds=.02, reset_seconds=.03,
            allocator_clear_seconds=.05, consumer_wait_seconds=7)
        result = summarize_segments([
            dict(cached=False, metrics=dict(engine=engine, cache_write_seconds=.4, library_spool_seconds=.2)),
            dict(cached=True, metrics=dict(engine=engine, cache_lookup_seconds=.1))])
        self.assertEqual(result['uncached_segments_measured'], 1)
        self.assertEqual(result['compute_real_time_factor'], .2)
        self.assertEqual(result['generator_consumer_wait_seconds'], 7)
        self.assertEqual(result['stages_seconds']['decoder'], .5)
        self.assertEqual(result['largest_measured_compute_stage'], 'generator_excluding_decoder')
        self.assertAlmostEqual(result['persistence_seconds']['cache_write_seconds'], .4)

    def test_no_stage_data_cannot_claim_inference_measurement(self):
        result = summarize_segments([dict(cached=True), dict(cached=False)])
        self.assertEqual(result['uncached_segments_measured'], 0)
        self.assertIsNone(result['compute_real_time_factor'])
        self.assertIsNone(result['largest_measured_compute_stage'])


if __name__ == '__main__':
    unittest.main()
