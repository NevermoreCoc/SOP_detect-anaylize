import unittest
from dataclasses import replace

from app.dataset.paint_step6_review import review_step6
from app.analysis.sop_analysis import Event


class PaintStep6ReviewTests(unittest.TestCase):
    def setUp(self):
        self.events=[Event('video',0,1,14,status='manual',completed=True,completed_units=1),
                     Event('video',2,3,11,status='manual',target_id='coupling_A',completed=True),
                     Event('video',4,5,12,status='manual',target_id='indicator',completed=True),
                     Event('video',6,7.3,11,status='manual',target_id='coupling_B',completed=True)]

    def test_one_dip_can_support_all_distinct_marks_without_certifying_tightening(self):
        r=review_step6(self.events,0,8)
        self.assertTrue(r['marking_conditions_confirmed'])
        self.assertFalse(r['automatic_action_recognition'])
        self.assertEqual(r['full_cycle_status'],'NOT_EVALUATED')

    def test_repeated_same_target_does_not_fill_missing_other_coupling(self):
        e=self.events[:-1]+[replace(self.events[-1],target_id='coupling_A')]
        self.assertFalse(review_step6(e,0,8)['marking_conditions_confirmed'])

    def test_clipped_last_mark_cannot_establish_completion(self):
        r=review_step6(self.events,0,7)
        self.assertFalse(r['marking_conditions_confirmed'])
        self.assertNotIn('coupling_B',r['marked_targets'])

    def test_model_labels_without_manual_confirmation_do_not_become_action_proof(self):
        e=[replace(x,status='predicted',confidence=.99) for x in self.events]
        self.assertFalse(review_step6(e,0,8)['marking_conditions_confirmed'])

    def test_paint_dip_after_first_mark_does_not_retroactively_fix_order(self):
        e=[replace(self.events[0],start_s=3,end_s=4)]+self.events[1:]
        r=review_step6(e,0,8)
        self.assertFalse(r['marking_conditions_confirmed'])
        self.assertTrue(r['issues'])

    def test_counters_or_labels_without_explicit_completion_are_insufficient(self):
        e=[replace(self.events[0],completed=None)]+self.events[1:]
        self.assertFalse(review_step6(e,0,8)['marking_conditions_confirmed'])


if __name__=='__main__':unittest.main()
