import unittest

from app.dataset.review_paint_temporal_trial import core_comparison,validate_join


class PaintTemporalReviewTests(unittest.TestCase):
    def test_unknown_transition_stays_out_of_core_denominator(self):
        rows=[{'source_frame_idx':str(i),'source_time_s':str(i/10),'label':'14' if i<2 else ''} for i in range(3)]
        predictions=[{'source_frame_idx':str(i),'source_time_s':i/10,'label':14 if i<2 else None,
                      'status':'predicted' if i<2 else 'unknown','confidence':.8} for i in range(3)]
        cores,details=core_comparison(rows,predictions,[{'id':'dip','label':14,'training_core_s':[0,.1]}])
        self.assertEqual(cores[0]['core_frames'],2)
        self.assertEqual(len(details),2)

    def test_same_time_from_wrong_source_frame_is_rejected(self):
        with self.assertRaises(ValueError):
            validate_join([{'source_frame_idx':'100','source_time_s':'0'}],
                          [{'source_frame_idx':'101','source_time_s':0}])

    def test_predicted_labels_cannot_be_promoted_to_completed_targets(self):
        with self.assertRaises(ValueError):
            validate_join([{'source_frame_idx':'100','source_time_s':'0'}],
                          [{'source_frame_idx':'100','source_time_s':0,'target_id':'coupling_A',
                            'label':11,'status':'predicted','completed':True}])


if __name__=='__main__':unittest.main()
