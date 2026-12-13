"""Synthetic media references, no live provider."""
from types import SimpleNamespace as NS
import unittest
from campaign.authoring import opening
from campaign.schema import Creative


class Playback(unittest.TestCase):
    def setUp(self):
        self.q=NS(question="Test a new opening.",as_of="2026-02-02")
        self.f=dict(segment="clip",delivery="flight",ms=4800,start_ms=4000,end_ms=7800,
                    visible_text="Pick a time",description="A pickup time selection menu",ocr=None)
        self.seg=dict(segment_report_id="clip",delivery_id="flight",segment_start_ms=4000,segment_end_ms=7800)
        self.t=dict(evidence=dict(video_segment_metrics=[self.seg],delivery_report=[dict(ad_id="ad",delivery_id="flight")]),media=[self.f])
        self.item=Creative(source_id="clip",reference="4–7.8 s",ad_variant_id="ad",element="opening",proposed_change="Start with that shot.")
    def edit(self):
        return opening(self.q,self.t,self.item,{"clip":"fact"})[0]

    def test_later_test_is_not_a_visual_object(self):
        from campaign.playback import target
        self.assertIsNone(target("Recommend what to bring into the opening of a later test."))

    def test_negative_description(self):
        self.q.question="Open with the pickup time selector."
        self.f["description"]="No pickup time selector is present"
        with self.assertRaises(ValueError): self.edit()

    def test_descriptive_observation_with_no_binary_predicate(self):
        self.f.update(cue="Describe the relevant creative",present=False,ocr="Pick a time")
        self.item.proposed_change='Show "Pick a time"'
        self.edit()
        self.f["ocr"]="Unavailable"
        with self.assertRaises(ValueError): self.edit()

    def test_negative_cue_never_attests_to_requested_scene(self):
        self.f.update(cue="Describe the relevant creative",present=False)
        self.q.question="Open with the pickup time selector."
        with self.assertRaises(ValueError): self.edit()

    def test_negative_specific_cue(self):
        self.f.update(cue="Show calendar",present=False)
        with self.assertRaises(ValueError): self.edit()

    def test_clock(self):
        self.item.reference="00:04-00:07.800"
        self.assertEqual(self.edit().reference,"4–7.8 s")

    def test_milliseconds(self):
        self.item.reference="4000–7800 ms"
        self.assertEqual(self.edit().reference,"4–7.8 s")

    def test_explicit_wrong_units(self):
        self.item.reference="4-7.8 ms"
        with self.assertRaises(ValueError): self.edit()

    def test_wrong_requested_scene(self):
        self.q.question="Compare the opening and the later delivery address selector. Recommend a new opening."
        with self.assertRaises(ValueError): self.edit()

    def test_exact_original_clock(self):
        from campaign.playback import interval
        for clock in ("4.000–7.800 s","4.000 seconds to 7.8 seconds","4000 ms — 7800 ms",
                      "0:04.000-0:07.8","4-7.8000","4s–7.8s"):
            with self.subTest(clock=clock): self.assertEqual(interval(clock),(4000,7800))
        self.assertEqual(interval("01:02.003–01:04.005"),(62003,64005))

    def test_no_rounding_guess(self):
        for text in ("4.0009–7.8","4000–7800","4–7.799","0–3.8","00:60–01:02",
                     "4000ms to 7.8s","-4 to 7.8","4:0–7.8","4–4","7.8–4","4–7.8 or 2–4"):
            self.item.reference=text
            with self.subTest(text=text),self.assertRaises(ValueError): self.edit()

    def test_contradiction_in_change(self):
        self.item.proposed_change="Use the shot at 0.0 to 3.8 seconds"
        with self.assertRaises(ValueError): self.edit()

    def test_sanitized_timestamp_field(self):
        from campaign.gemini_validation import diagnostic
        from campaign.provider import Answer
        self.item.reference="PRIVATE"
        with self.assertRaises(ValueError) as e: self.edit()
        self.assertEqual(diagnostic(e.exception,Answer)["path"],["recommendations",0,"reference"])

    def test_segment_is_half_open(self):
        self.f["ms"]=4000
        self.edit()
        for v in (3999,7800,7801,4000.2,True):
            self.f["ms"]=v
            with self.subTest(v=v),self.assertRaises(ValueError): self.edit()

    def test_cross_delivery(self):
        self.f["delivery"]="other"
        with self.assertRaises(ValueError): self.edit()

    def test_wrong_ad(self):
        self.item.ad_variant_id="other"
        with self.assertRaises(ValueError): self.edit()

    def test_future_segment(self):
        self.seg["reported_on"]="2026-03-01"
        with self.assertRaises(ValueError): self.edit()

    def test_ambiguous_owner(self):
        self.t["evidence"]["video_segment_metrics"].append(dict(self.seg))
        with self.assertRaises(ValueError): self.edit()

    def test_wrong_window(self):
        self.f["start_ms"]=0
        with self.assertRaises(ValueError): self.edit()

    def test_canonical_millisecond_label(self):
        from campaign.playback import label
        self.assertEqual(label(7102,10005),"7.102–10.005 s")

    def test_original_offset_no_silent_shift(self):
        self.item.reference="0–3.8 s"
        with self.assertRaises(ValueError): self.edit()

    def scene(self):
        from campaign.playback import witnesses
        self.t["scene_selection"]="verified_frame_v1"
        self.q.question="Compare the opening and the later pickup-time selector. Recommend an opening test."
        self.item.reference="clip"
        self.item.proposed_change=next(iter(witnesses(self.q.question,self.t["evidence"],self.t["media"],{"clip"},self.q.as_of)))

    def test_verified_selection(self):
        self.scene()
        self.assertEqual(self.edit().reference,"4–7.8 s")
        self.assertEqual(self.t["scene_binding"]["frame_ms"],4800)
        self.assertIn("pickup-time selector",self.edit().proposed_change)

    def test_observation_is_not_segment_onset(self):
        self.scene()
        edit=self.edit()
        self.assertIn("as seen at 4.8 s.",edit.proposed_change)
        self.assertEqual(edit.reference,"4–7.8 s")

    def test_wrong_frame_id(self):
        self.scene()
        self.f["ms"]=4999
        with self.assertRaises(ValueError): self.edit()

    def test_negated_scene(self):
        self.scene()
        self.f["description"]="No pickup time selector visible"
        with self.assertRaises(ValueError): self.edit()

    def test_reuse_does_not_allow_original_citation(self):
        self.scene()
        self.seg["segment_report_id"]="other"
        with self.assertRaises(ValueError): self.edit()

    def test_changed_cue_invalidates_witness(self):
        self.scene()
        self.f["cue"]="Read fine print"
        with self.assertRaises(ValueError): self.edit()

    def test_asset_and_sampling_identity(self):
        from campaign.inference import frame_identity
        frame=dict(self.f,sha256="file",frame_sha256="pixels",crop_pct=100)
        def identity(**overrides):
            return frame_identity([(dict(frame,**overrides),None)])
        self.assertEqual(identity(),identity(delivery="other",segment="new"))
        for k,v in (("sha256","other"),("frame_sha256","change"),("ms",4900),("crop_pct",80),("end_ms",7700)):
            self.assertNotEqual(identity(),identity(**{k:v}))

    def test_boolean_not_timestamp(self):
        from campaign.playback import bounds
        with self.assertRaises(ValueError): bounds(dict(self.seg,segment_start_ms=False))
