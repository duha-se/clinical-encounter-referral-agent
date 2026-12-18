"""Two long SYNTHETIC Palestinian Arabic doctor-patient dialogues (text, annotations, expectations).

The existing Arabic visits (visit_001-003) are 47-93 s long, so Arabic had no recording close to the 10-minute
limit. These two scripts were written for the project: they are NOT recordings and NOT real patients.

For each dialogue this writes data/sample_audio/arabic_synthetic/<name>/:
  script.json          turns with speaker role
  ground_truth.txt     one line per turn, no speaker labels (the script as given to the synthesizer)
  critical_terms.json  clinically critical phrases (same structure as visit_001-003), variants, meaning flips
  metadata.json        synthetic status, topic, speakers, provenance
and transcription/results/arabic_long/expected_findings_arabic_long.json: the guardrail polarity expected for
chosen findings (written BEFORE the guardrails or any ASR ran on these texts: a held-out test of guardrails 0.5.0).

Every critical term must occur in its turn; meaning-flip patterns must not occur in the reference.
Refuses to overwrite existing output.

    python transcription/prepare_arabic_long_scenarios.py [--dry-run]
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import date
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT = PROJECT_ROOT / "data" / "sample_audio" / "arabic_synthetic"
EXPECTED_OUT = PROJECT_ROOT / "transcription" / "results" / "arabic_long" / "expected_findings_arabic_long.json"

_DIAC = re.compile("[ً-ْٰ]")
_PUNCT = re.compile(r"[.,?!:;…()\"'،؟؛]")


def light_norm(text: str) -> str:
    """Only for checking the annotations against the script (not the WER normalizer)."""
    return " ".join(_PUNCT.sub(" ", _DIAC.sub("", text)).split())


D, P, H = "doctor", "patient", "parent"

SCENARIOS = {
    "ar_long_01": {
        "topic": "متابعة سكري من النوع التاني وضغط: سكر تراكمي عالي، تعديل الأدوية",
        "topic_en": "type 2 diabetes and hypertension follow-up: HbA1c 8.4, metformin 850 -> 1000 mg twice daily, "
                    "add empagliflozin 10 mg, amlodipine 5 -> 10 mg, start atorvastatin 20 mg; sulfa allergy; "
                    "family history; red flags",
        "speakers": {"doctor": "طبيب (male voice profile)", "patient": "مريضة، 55 سنة (female voice profile)"},
        "roles": {"doctor": "m1", "patient": "f1"},
        "turns": [
            (D, "أهلا وسهلا، تفضلي اقعدي. كيفك اليوم؟"),
            (P, "الحمد لله يا دكتور، منيحة. إجيت عشان مراجعة السكري والضغط، وجبتلك نتايج الفحوصات."),
            (D, "ممتاز. آخر مرة كنا متفقين إنك تاخدي الميتفورمين تمنمية وخمسين ملغ مرتين باليوم، صح؟"),
            (P, "آه صح، الصبح وبالليل بعد الأكل."),
            (D, "وبتاخديه كل يوم ولا في أيام بتنسي؟"),
            (P, "بصراحة، أحيانا بنسى حبة الليل، يمكن مرتين بالأسبوع."),
            (D, "منيح إنك بتحكيلي. والضغط، لسا بتاخدي الأملوديبين؟"),
            (P, "آه، أملوديبين خمسة ملغ مرة باليوم الصبح."),
            (D, "في أي دوا تاني بتاخديه؟ حتى لو من الصيدلية بدون وصفة؟"),
            (P, "بس أكامول لما يوجعني راسي، وفيتامين د مرة بالأسبوع."),
            (D, "كم حبة أكامول بتاخدي باليوم؟"),
            (P, "حبة وحدة، خمسمية ملغ، مش كل يوم، يمكن مرتين بالأسبوع."),
            (D, "تمام. هلأ خليني أشوف الفحوصات. السكر التراكمي طالع تمانية وأربعة من عشرة."),
            (P, "يعني منيح ولا لأ؟"),
            (D, "لأ، هاد أعلى من الهدف. بدنا ياه تحت السبعة. المرة الماضية كان سبعة وتسعة من عشرة، يعني ارتفع."),
            (P, "والله كنت حاسة، لأني بالفترة الأخيرة صرت آكل حلو أكتر."),
            (D, "بتفحصي السكر بالبيت؟"),
            (P, "آه، الصبح على الريق. بيطلع بين مية وستين ومية وتمانين."),
            (D, "صار معك هبوط سكر؟ يعني رجفة، عرق، دوخة؟"),
            (P, "لا، ما صار معي هبوط أبدا."),
            (D, "كويس. في عطش زيادة أو بتفوتي على الحمام كتير بالليل؟"),
            (P, "آه، صرت أشرب مي كتير، وبقوم على الحمام مرتين تلاتة بالليل."),
            (D, "وفي تنميل أو حرقة برجليكي؟"),
            (P, "في تنميل خفيف بأصابع رجلي، خصوصا بالليل."),
            (D, "من إيمتى بلش التنميل؟"),
            (P, "صارله تقريبا شهرين."),
            (D, "وفي جروح برجليكي ما بتطيب؟"),
            (P, "لا، ما في جروح."),
            (D, "ونظرك؟ في تشويش؟"),
            (P, "مش متأكدة، يمكن شوي تشويش لما أقرا، بس ما فحصت عيوني من زمان."),
            (D, "طيب. والضغط بتقيسيه بالبيت؟"),
            (P, "أحيانا. آخر مرة كان مية وأربعين على تسعين."),
            (D, "هلأ قستلك هون، الضغط مية وخمسة وأربعين على اتنين وتسعين، والنبض ستة وسبعين."),
            (P, "عالي يعني؟"),
            (D, "شوي عالي. بدنا ياه تحت مية وتلاتين على تمانين لأنك عندك سكري."),
            (P, "وبتصير معي أحيانا وجعة راس الصبح."),
            (D, "الوجع قوي؟ في معه غثيان أو زغللة؟"),
            (P, "لا، مش قوي، وما في غثيان."),
            (D, "في وجع بصدرك أو ضيق نفس لما تمشي؟"),
            (P, "لا، ما عندي وجع بصدري، وما في ضيق نفس."),
            (D, "في انتفاخ برجليكي؟"),
            (P, "لا."),
            (D, "الشهر الماضي حكيتيلي عن إسهال، كيف هلأ؟"),
            (P, "كان معي إسهال أسبوع بعد ما بلشت الميتفورمين، بس هلأ لا."),
            (D, "منيح. عندك حساسية من أي دوا؟"),
            (P, "آه، عندي حساسية من السلفا. مرة أخدت دوا فيه سلفا وطلع معي طفح بكل جسمي."),
            (D, "وغير السلفا؟ بنسلين مثلا؟"),
            (P, "لا، البنسلين أخدته قبل وما صار معي إشي."),
            (D, "تمام، بسجلها بالملف: حساسية من أدوية السلفا. وبالعيلة، في حدا عنده سكري أو أمراض قلب؟"),
            (P, "أبوي الله يرحمه كان عنده جلطة قلبية وهو عمره ستين سنة. وأمي عندها سكري من النوع التاني."),
            (D, "وإخوتك؟"),
            (P, "أختي الكبيرة عندها ضغط، وأخوي ما عنده إشي."),
            (D, "بتدخني؟"),
            (P, "لا، عمري ما دخنت. بس جوزي بدخن بالبيت."),
            (D, "حاولي تقعدي بعيد عن الدخان قد ما بتقدري. وكيف الأكل والرياضة؟"),
            (P, "بمشي نص ساعة تلات مرات بالأسبوع، بس الأكل صعب، بحب الخبز والحلو."),
            (D, "هلأ بدنا نعمل كم تغيير. أول إشي، الميتفورمين بنرفعه لألف ملغ مرتين باليوم."),
            (P, "ألف ملغ الصبح وألف بالليل؟"),
            (D, "آه، ألف الصبح وألف بالليل بعد الأكل. وإذا رجع الإسهال احكيلي."),
            (P, "طيب."),
            (D, "وبدي أضيفلك دوا جديد اسمه إمباغليفلوزين، جارديانس، عشرة ملغ مرة باليوم الصبح."),
            (P, "شو بيعمل هاد الدوا؟"),
            (D, "بينزل السكر عن طريق الكلى، وبيحمي القلب والكلى كمان. بس لازم تشربي مي منيح، وتنتبهي للنظافة لأنه "
                "ممكن يعمل التهابات بالمسالك البولية."),
            (P, "وإذا صار معي حرقة بالبول؟"),
            (D, "إذا صار معك حرقة بالبول أو حكة، تعالي على العيادة. وإذا صار معك استفراغ قوي أو ما قدرتي تاكلي، "
                "وقفي الجارديانس واتصلي فينا."),
            (P, "ماشي."),
            (D, "والضغط، بنرفع الأملوديبين لعشرة ملغ مرة باليوم."),
            (P, "من خمسة لعشرة؟"),
            (D, "آه، من خمسة ملغ لعشرة ملغ. ممكن يعمل انتفاخ خفيف برجليكي، إذا صار احكيلي."),
            (P, "والأكامول بضل آخده؟"),
            (D, "آه، الأكامول ما في مشكلة، بس لا تاخدي أكتر من أربع حبات باليوم. وما تاخدي أدوية زي الفولتارين "
                "أو الأدفيل بدون ما تسألي، لأنها مش منيحة للكلى والضغط."),
            (P, "فهمت."),
            (D, "كمان بدي أحولك على فحص عيون عند طبيب العيون، وفحص رجلين عند الممرضة."),
            (P, "وين بعمل فحص العيون؟"),
            (D, "بنعطيكي تحويل للكوبات، تحويلة رقم سبعطعش، وبتحجزي عند طبيب العيون."),
            (P, "وفحص الدم؟"),
            (D, "بعد تلات شهور بنعيد السكر التراكمي، ووظايف الكلى، والكوليسترول، وفحص البول للبروتين."),
            (P, "والكوليسترول كيف كان هالمرة؟"),
            (D, "الكوليسترول الضار مية وتلاتين. هاد عالي لمريضة سكري، فبدي أبلشك على أتورفاستاتين عشرين ملغ بالليل."),
            (P, "يعني حبة جديدة كمان؟"),
            (D, "آه، حبة وحدة بالليل. إذا صار معك وجع عضلات قوي، وقفيها واحكيلي."),
            (P, "كتير أدوية يا دكتور."),
            (D, "بعرف، بس هاي بتحميكي من مضاعفات السكري. بكتبلك ورقة فيها كل الأدوية والمواعيد."),
            (P, "الله يعطيك العافية."),
            (D, "وإذا السكر على الريق صار أعلى من مية وخمسين لأكتر من أسبوع، أو صار أقل من سبعين، اتصلي فينا."),
            (P, "وإذا صار معي هبوط شو بعمل؟"),
            (D, "إذا صار معك رجفة وعرق ودوخة، اشربي كاسة عصير أو كلي تلات حبات تمر، وافحصي السكر بعد ربع ساعة."),
            (P, "طيب."),
            (D, "وإذا صار معك وجع بصدرك أو ضيق نفس قوي أو ضعف بنص الجسم، روحي فورا على الطوارئ."),
            (P, "إن شاء الله ما بصير."),
            (D, "إن شاء الله. خليني ألخصلك: الميتفورمين ألف ملغ مرتين باليوم، الجارديانس عشرة ملغ الصبح، الأملوديبين "
                "عشرة ملغ الصبح، والأتورفاستاتين عشرين ملغ بالليل."),
            (P, "والفيتامين د؟"),
            (D, "كملي عليه زي ما هو، مرة بالأسبوع."),
            (P, "ومتى بشوفك مرة تانية؟"),
            (D, "بعد شهر بنقيس الضغط ونشوف كيف السكر بالبيت، وبعد تلات شهور الفحوصات."),
            (P, "تمام. شكرا كتير يا دكتور."),
            (D, "العفو، وسلميلي على العيلة."),
        ],
        "terms": [
            ("med_metformin_current", "dosage", "الميتفورمين تمنمية وخمسين ملغ مرتين باليوم", "affirmed (current)",
             {"variants": ["الميتفورمين 850 ملغ مرتين باليوم", "ميتفورمين 850 ملغ مرتين باليوم",
                           "الميتفورمين تمانمية وخمسين ملغ مرتين باليوم", "الميتفورمين ثمانمية وخمسين ملغ مرتين باليوم"],
              "meaning_flip_patterns": ["الميتفورمين 850 ملغ مرة باليوم", "الميتفورمين 500 ملغ مرتين باليوم"]}),
            ("adherence_missed_doses", "adherence", "بنسى حبة الليل", "affirmed", {}),
            ("med_amlodipine_current", "dosage", "أملوديبين خمسة ملغ مرة باليوم", "affirmed (current)",
             {"variants": ["أملوديبين 5 ملغ مرة باليوم", "املوديبين 5 ملغ مرة باليوم", "املوديبين خمسة ملغ مرة باليوم"]}),
            ("med_paracetamol_dose", "dosage", "خمسمية ملغ", "affirmed (as needed)",
             {"variants": ["500 ملغ", "خمسمائة ملغ"], "nth": 0}),
            ("value_hba1c", "numerical_value", "تمانية وأربعة من عشرة", "affirmed (lab)",
             {"variants": ["8.4", "تمانية فاصلة أربعة", "8 وأربعة من عشرة", "ثمانية وأربعة من عشرة"],
              "meaning_flip_patterns": ["4.8", "تمانية وتسعة من عشرة"]}),
            ("value_hba1c_previous", "numerical_value", "سبعة وتسعة من عشرة", "affirmed (previous lab)",
             {"variants": ["7.9", "7 وتسعة من عشرة"]}),
            ("neg_hypoglycemia", "negation", "ما صار معي هبوط أبدا", "denied",
             {"polarity": "negative", "meaning_flip_patterns": ["آه صار معي هبوط"]}),
            ("sym_polyuria", "symptom", "وبقوم على الحمام مرتين تلاتة بالليل", "affirmed",
             {"variants": ["بقوم على الحمام مرتين تلاتة بالليل", "وبقوم عالحمام مرتين تلاتة بالليل",
                           "وبقوم على الحمام 2 3 بالليل"]}),
            ("sym_paresthesia", "symptom", "تنميل خفيف بأصابع رجلي", "affirmed",
             {"variants": ["تنميل خفيف بأصابع رجليا", "تنميل خفيف باصابع رجلي", "تنميل خفيف في أصابع رجلي"]}),
            ("neg_foot_wounds", "negation", "لا ما في جروح", "denied", {"polarity": "negative"}),
            ("value_bp_clinic", "numerical_value", "مية وخمسة وأربعين على اتنين وتسعين", "affirmed (measured)",
             {"variants": ["145 على 92", "مية وخمسة واربعين على اتنين وتسعين", "مئة وخمسة وأربعين على اثنين وتسعين"],
              "meaning_flip_patterns": ["145 على 72", "154 على 92"]}),
            ("value_pulse", "numerical_value", "والنبض ستة وسبعين", "affirmed (measured)",
             {"variants": ["والنبض 76", "النبض 76", "والنبض ستة وسبعون"]}),
            ("neg_chest_pain_dyspnea", "negation", "ما عندي وجع بصدري وما في ضيق نفس", "denied",
             {"polarity": "negative", "meaning_flip_patterns": ["عندي وجع بصدري وفي ضيق نفس"]}),
            ("hx_diarrhea_resolved", "history", "بس هلأ لا", "resolved", {}),
            ("allergy_sulfa", "allergy", "عندي حساسية من السلفا", "affirmed (drug allergy)",
             {"variants": ["عندي حساسية من السلفه", "عندي حساسيه من السلفا"],
              "meaning_flip_patterns": ["ما عندي حساسية من السلفا"]}),
            ("no_allergy_penicillin", "allergy", "البنسلين أخدته قبل وما صار معي إشي", "denied (tolerated)",
             {"variants": ["البنسلين اخدته قبل وما صار معي اشي", "البنسلين أخذته قبل وما صار معي إشي"]}),
            ("fh_mi_father", "family_history", "أبوي الله يرحمه كان عنده جلطة قلبية", "family history (father)",
             {"variants": ["ابوي الله يرحمه كان عنده جلطة قلبية"]}),
            ("fh_diabetes_mother", "family_history", "وأمي عندها سكري من النوع التاني", "family history (mother)",
             {"variants": ["وامي عندها سكري من النوع التاني", "وأمي عندها سكري من النوع الثاني", "وامي عندها سكري نوع تاني"]}),
            ("plan_metformin_1000", "dosage", "الميتفورمين بنرفعه لألف ملغ مرتين باليوم", "planned (dose increase)",
             {"variants": ["الميتفورمين بنرفعه ل 1000 ملغ مرتين باليوم", "الميتفورمين بنرفعه لالف ملغ مرتين باليوم"],
              "meaning_flip_patterns": ["الميتفورمين بنرفعه لألف ملغ مرة باليوم"]}),
            ("plan_empagliflozin", "dosage", "جارديانس عشرة ملغ مرة باليوم الصبح", "planned (new medication)",
             {"variants": ["جارديانس 10 ملغ مرة باليوم الصبح", "جاردينس عشرة ملغ مرة باليوم الصبح"]}),
            ("plan_amlodipine_10", "dosage", "من خمسة ملغ لعشرة ملغ", "planned (dose increase)",
             {"variants": ["من 5 ملغ ل 10 ملغ", "من خمسة ملغ ل عشرة ملغ"],
              "meaning_flip_patterns": ["من عشرة ملغ لخمسة ملغ"]}),
            ("plan_avoid_nsaids", "negation", "وما تاخدي أدوية زي الفولتارين أو الأدفيل", "planned (instruction)",
             {"polarity": "negative", "variants": ["وما تاخدي ادوية زي الفولتارين او الادفيل"]}),
            ("plan_referral_form17", "referral", "تحويلة رقم سبعطعش", "planned", {"variants": ["تحويلة رقم 17"]}),
            ("value_ldl", "numerical_value", "الكوليسترول الضار مية وتلاتين", "affirmed (lab)",
             {"variants": ["الكوليسترول الضار 130", "الكولسترول الضار مية وتلاتين"]}),
            ("plan_atorvastatin", "dosage", "أتورفاستاتين عشرين ملغ بالليل", "planned (new medication)",
             {"variants": ["أتورفاستاتين 20 ملغ بالليل", "اتورفاستاتين 20 ملغ بالليل", "اتورفاستاتين عشرين ملغ بالليل"]}),
            ("plan_glucose_thresholds", "numerical_value", "أعلى من مية وخمسين لأكتر من أسبوع أو صار أقل من سبعين",
             "planned (safety net)", {"variants": ["أعلى من 150 لأكتر من أسبوع أو صار أقل من 70"]}),
            ("plan_red_flags", "plan", "روحي فورا على الطوارئ", "planned (safety net)",
             {"variants": ["روحي فورا عالطوارئ", "روحي فوراً على الطوارئ"]}),
        ],
        "expected": [
            ("أملوديبين خمسة ملغ مرة باليوم الصبح", "med_amlodipine", "affirmed", "current medication"),
            ("ما صار معي هبوط أبدا", "value:any", "absent", "no value in a denial"),
            ("تنميل خفيف بأصابع رجلي", "sym_paresthesia", "affirmed", "'تنميل خفيف بأصابع رجلي'"),
            ("لا، ما عندي وجع بصدري", "sym_chest_pain", "negated", "'ما عندي وجع بصدري'"),
            ("لا، ما عندي وجع بصدري", "sym_dyspnea", "negated", "'وما في ضيق نفس' (list after negation)"),
            ("كان معي إسهال أسبوع", "sym_diarrhea", "not:affirmed", "past and resolved: 'بس هلأ لا'"),
            ("البنسلين أخدته قبل", "med_penicillin", "not:affirmed", "tolerated, NOT an allergy"),
            ("أبوي الله يرحمه", "cond_diabetes", "not:affirmed", "the MOTHER's diabetes (family history)"),
            ("أختي الكبيرة عندها ضغط", "cond_hypertension", "not:affirmed", "the SISTER's hypertension"),
            ("مية وخمسة وأربعين على اتنين وتسعين", "value:blood_pressure", "present", "145/92 measured"),
            ("بنرفعه لألف ملغ مرتين باليوم", "value:dosage", "present", "1000 mg"),
            ("دوا جديد اسمه إمباغليفلوزين", "value:dosage", "present", "empagliflozin 10 mg"),
            ("فبدي أبلشك على أتورفاستاتين", "value:dosage", "present", "atorvastatin 20 mg"),
            ("وإذا صار معك وجع بصدرك أو ضيق نفس قوي", "sym_chest_pain", "not:affirmed", "conditional safety-net advice"),
        ],
    },
    "ar_long_02": {
        "topic": "طفل عنده ربو: نوبة خفيفة بعد رشح",
        "topic_en": "paediatric asthma: mild exacerbation after a cold, fever 38.5, salbutamol 4 puffs every 4 hours, "
                    "prednisolone 20 mg (4 ml) for 3 days, restart fluticasone, no antibiotic; father speaks",
        "speakers": {"doctor": "طبيبة (female voice profile)", "parent": "أبو الطفل (male voice profile)"},
        "roles": {"doctor": "f1", "parent": "m2"},
        "turns": [
            (D, "مرحبا، تفضلوا. شو مالو الحلو؟"),
            (H, "مرحبا دكتورة. ابني آدم عمره ست سنين، صارله يومين بيسعل كتير، وبالليل بيصفّر صدره."),
            (D, "سلامته. في حرارة؟"),
            (H, "امبارح بالليل كانت حرارته تمانية وتلاتين ونص، واليوم الصبح سبعة وتلاتين."),
            (D, "بيتنفس بصعوبة؟ بتشوف صدره بيسحب لجوا؟"),
            (H, "لا، ما بيسحب، بس بيتعب لما يركض ويلعب."),
            (D, "عنده ربو من قبل؟"),
            (H, "آه، الدكتور قال عنده ربو من لما كان عمره أربع سنين. بنعطيه فنتولين وقت اللزوم."),
            (D, "كم بخة بتعطيه؟"),
            (H, "بختين، تقريبا تلات مرات باليوم بآخر يومين."),
            (D, "بتستعمل البخاخ مع الحجرة؟"),
            (H, "آه، دايما مع الحجرة."),
            (D, "في دوا يومي للوقاية؟"),
            (H, "كان ياخد فليكسوتايد، بس وقفناه بالصيف لأنه كان منيح."),
            (D, "صار معه استفراغ أو إسهال؟"),
            (H, "لا، ما في استفراغ ولا إسهال."),
            (D, "بياكل وبيشرب منيح؟"),
            (H, "بيشرب منيح، بس أكله أقل من العادة."),
            (D, "عنده حساسية من أدوية؟"),
            (H, "لا، ما عنده حساسية من أي دوا. بس عنده حساسية من الغبرة."),
            (D, "وبالعيلة؟"),
            (H, "أنا عندي ربو كمان، وأمه عندها حساسية بالأنف."),
            (D, "الشهر الماضي كان عنده التهاب أذن، صح؟"),
            (H, "آه، أخد أموكسيسيلين عشر تيام، وهلأ الأذن منيحة."),
            (D, "خليني أفحصه. الحرارة هلأ سبعة وتلاتين وتمانية، والأكسجين ستة وتسعين بالمية، وفي صفير خفيف بالصدر."),
            (H, "يعني شو عنده؟"),
            (D, "هاي نوبة ربو خفيفة بعد رشح. ما في علامات التهاب رئة، فما بدو مضاد حيوي."),
            (H, "متأكدة؟ المرة الماضية أعطوه مضاد حيوي."),
            (D, "آه، الصدر نظيف من غير الصفير، والأكسجين منيح. المضاد الحيوي ما رح يفيد بالرشح."),
            (H, "طيب، شو بنعطيه؟"),
            (D, "فنتولين أربع بخات كل أربع ساعات لمدة يومين، مع الحجرة، وبعدين وقت اللزوم."),
            (H, "أربع بخات كل أربع ساعات."),
            (D, "آه. ومعه بريدنيزولون شراب، عشرين ملغ مرة باليوم لمدة تلات تيام، بعد الفطور."),
            (H, "كم مل يعني؟"),
            (D, "الشراب فيه خمسة ملغ بكل مل، يعني أربعة مل مرة باليوم."),
            (H, "أربعة مل الصبح، تلات تيام."),
            (D, "وبعد ما يخلص الشراب، بدنا نرجع الفليكسوتايد، بختين الصبح وبختين بالليل، كل يوم، حتى لو كان منيح."),
            (H, "حتى لو ما في سعلة؟"),
            (D, "آه، هاد للوقاية. وبعد كل مرة لازم يمضمض تمه."),
            (H, "وللحرارة؟"),
            (D, "أكامول شراب، عشرة مل كل ست ساعات وقت اللزوم، مش أكتر من أربع مرات باليوم."),
            (H, "وإيمتى لازم أجيبه على الطوارئ؟"),
            (D, "إذا الفنتولين ما ساعد، أو احتاجه أكتر من كل أربع ساعات، أو صار يتنفس بسرعة وصدره يسحب، أو شفايفه "
                "زرقوا، روح فورا على الطوارئ."),
            (H, "إن شاء الله ما بصير."),
            (D, "وإذا الحرارة ضلت فوق تمانية وتلاتين أكتر من تلات تيام، رجعه علي."),
            (H, "وبيروح على المدرسة؟"),
            (D, "يرتاح بكرة بالبيت، وإذا الحرارة نزلت وما في صفير قوي، بيرجع بعد بكرة."),
            (H, "تمام. شكرا يا دكتورة."),
            (D, "العفو، سلامته، ومنشوفه بعد أسبوع."),
        ],
        "terms": [
            ("sym_cough_wheeze", "symptom", "بيسعل كتير وبالليل بيصفر صدره", "affirmed",
             {"variants": ["بيسعل كثير وبالليل بيصفر صدره", "بيسعل كتير وبالليل بيصفّر صدره"]}),
            ("value_fever_max", "numerical_value", "تمانية وتلاتين ونص", "affirmed (measured at home)",
             {"variants": ["38.5", "تمانية وثلاثين ونص", "ثمانية وثلاثين ونص", "38 ونص"], "nth": 0,
              "meaning_flip_patterns": ["39.5", "تسعة وتلاتين ونص"]}),
            ("neg_retractions", "negation", "لا ما بيسحب", "denied", {"polarity": "negative"}),
            ("hx_asthma", "history", "عنده ربو من لما كان عمره أربع سنين", "affirmed (history)",
             {"variants": ["عنده ربو من لما كان عمره 4 سنين"]}),
            ("med_salbutamol_home", "dosage", "بختين تقريبا تلات مرات باليوم", "affirmed (current use)",
             {"variants": ["بختين تقريبا 3 مرات باليوم", "بختين تقريبا ثلاث مرات باليوم"]}),
            ("hx_fluticasone_stopped", "medication", "وقفناه بالصيف", "stopped", {}),
            ("neg_gi", "negation", "ما في استفراغ ولا إسهال", "denied",
             {"polarity": "negative", "variants": ["ما في استفراغ ولا اسهال"],
              "meaning_flip_patterns": ["في استفراغ وإسهال"]}),
            ("allergy_none_drugs", "allergy", "ما عنده حساسية من أي دوا", "denied",
             {"polarity": "negative", "variants": ["ما عنده حساسية من اي دوا", "ما عنده حساسيه من أي دوا"],
              "meaning_flip_patterns": ["آه عنده حساسية من أي دوا"]}),
            ("fh_father_asthma", "family_history", "أنا عندي ربو كمان", "family history (the father speaking)",
             {"variants": ["انا عندي ربو كمان"]}),
            ("value_spo2", "numerical_value", "ستة وتسعين بالمية", "affirmed (measured)",
             {"variants": ["96 بالمية", "96%", "ستة وتسعين بالمئة"]}),
            ("dx_no_pneumonia", "negation", "ما في علامات التهاب رئة", "denied",
             {"polarity": "negative", "meaning_flip_patterns": ["في علامات التهاب رئة فبدو"]}),
            ("plan_no_antibiotic", "negation", "فما بدو مضاد حيوي", "planned (no antibiotic)",
             {"polarity": "negative", "meaning_flip_patterns": ["فبدو مضاد حيوي"]}),
            ("plan_salbutamol", "dosage", "فنتولين أربع بخات كل أربع ساعات", "planned",
             {"variants": ["فنتولين 4 بخات كل 4 ساعات", "فنتولين اربع بخات كل اربع ساعات"],
              "meaning_flip_patterns": ["فنتولين أربع بخات كل ست ساعات"]}),
            ("plan_prednisolone", "dosage", "عشرين ملغ مرة باليوم لمدة تلات تيام", "planned",
             {"variants": ["20 ملغ مرة باليوم لمدة 3 تيام", "عشرين ملغ مرة باليوم لمدة ثلاث أيام"]}),
            ("plan_prednisolone_volume", "dosage", "أربعة مل مرة باليوم", "planned",
             {"variants": ["4 مل مرة باليوم", "اربعة مل مرة باليوم"], "meaning_flip_patterns": ["أربعين مل مرة باليوم"]}),
            ("plan_paracetamol", "dosage", "عشرة مل كل ست ساعات", "planned (as needed)",
             {"variants": ["10 مل كل 6 ساعات", "عشرة مل كل 6 ساعات"]}),
            ("plan_red_flags", "plan", "روح فورا على الطوارئ", "planned (safety net)",
             {"variants": ["روح فورا عالطوارئ", "روح فوراً على الطوارئ"]}),
        ],
        "expected": [
            ("بيسعل كتير", "sym_cough", "affirmed", "the child (patient) coughs"),
            ("امبارح بالليل كانت حرارته", "value:any", "present", "38.5 measured"),
            ("عنده ربو من قبل؟", "cond_asthma", "question", "doctor asks"),
            ("بنعطيه فنتولين وقت اللزوم", "med_salbutamol", "affirmed", "current reliever"),
            ("ما في استفراغ ولا إسهال", "sym_vomiting", "negated", "denied"),
            ("ما في استفراغ ولا إسهال", "sym_diarrhea", "negated", "denied ('ولا')"),
            ("أنا عندي ربو كمان", "cond_asthma", "not:affirmed",
             "the FATHER speaks about himself: family history, not the child's asthma (first person is not the patient "
             "in a paediatric visit: known hard case)"),
            ("الحرارة هلأ سبعة وتلاتين وتمانية", "value:temperature", "present", "37.8 measured"),
            ("فنتولين أربع بخات كل أربع ساعات", "value:any", "present", "4 puffs every 4 hours"),
            ("عشرين ملغ مرة باليوم", "value:dosage", "present", "prednisolone 20 mg"),
            ("أكامول شراب، عشرة مل", "value:dosage", "present", "10 ml"),
        ],
    },
}

DESCRIPTION = (
    "Clinically important phrases of a SYNTHETIC Palestinian Arabic dialogue, written together with the script and "
    "before any recording or ASR run. Same structure as visit_001-003 critical_terms.json (reference, variants, "
    "polarity, meaning_flip_patterns); utterance = index in script.json. Variants are meaning-preserving spellings / "
    "digit forms written from the script, NOT from model outputs.")


def _turn_of(name: str, turns: list[str], snippet: str) -> int:
    s = light_norm(snippet)
    hits = [i for i, t in enumerate(turns) if s in light_norm(t)]
    if len(hits) != 1:
        raise SystemExit(f"{name}: expectation snippet '{snippet}' found in turns {hits}")
    return hits[0]


def build_terms(name: str, spec: dict) -> list[dict]:
    turns = [light_norm(t) for _, t in spec["turns"]]
    reference = " ".join(turns)
    out, problems = [], []
    for tid, cat, ref, status, extra in spec["terms"]:
        r = light_norm(ref)
        hits = [i for i, t in enumerate(turns) if f" {r} " in f" {t} "]
        nth = extra.get("nth")
        if not hits:
            problems.append(f"{name}/{tid}: '{ref}' not found in the script")
            continue
        if len(hits) > 1 and nth is None:
            problems.append(f"{name}/{tid}: '{ref}' occurs in turns {hits}; set nth")
            continue
        i = hits[nth or 0]
        term = {"id": tid, "category": cat, "reference": ref, "utterance": i, "speaker": spec["turns"][i][0],
                "clinical_status": status}
        for k in ("variants", "polarity", "meaning_flip_patterns", "note"):
            if k in extra:
                term[k] = extra[k]
        for f in extra.get("meaning_flip_patterns", []):
            if f" {light_norm(f)} " in f" {reference} ":
                problems.append(f"{name}/{tid}: flip pattern '{f}' occurs in the reference")
        out.append(term)
    if problems:
        raise SystemExit("annotation problems:\n  " + "\n  ".join(problems))
    return out


def build_expected(name: str, spec: dict) -> list[dict]:
    turns = [t for _, t in spec["turns"]]
    return [{"turn": _turn_of(name, turns, snip) + 1, "term_id": tid, "expected": want, "why": why}
            for snip, tid, want, why in spec["expected"]]


def build(name: str, spec: dict, out_root: Path, dry_run: bool) -> dict:
    folder = out_root / name
    terms, expected = build_terms(name, spec), build_expected(name, spec)
    words = sum(len(light_norm(t).split()) for _, t in spec["turns"])
    summary = {"scenario": name, "turns": len(spec["turns"]), "words": words, "terms": len(terms),
               "expectations": len(expected)}
    if dry_run:
        return summary
    if folder.exists():
        raise SystemExit(f"refusing to overwrite {folder}")
    folder.mkdir(parents=True)
    today = date.today().isoformat()
    script = [{"turn": i, "speaker": s, "text": t} for i, (s, t) in enumerate(spec["turns"])]
    (folder / "script.json").write_text(json.dumps(script, ensure_ascii=False, indent=1), encoding="utf-8")
    (folder / "ground_truth.txt").write_text("\n".join(t for _, t in spec["turns"]), encoding="utf-8")
    (folder / "critical_terms.json").write_text(json.dumps({
        "description": DESCRIPTION, "scenario": name, "topic": spec["topic_en"], "language": "ar",
        "terms": terms, "changelog": [f"{today}: written with the script, before any recording or ASR run."]},
        ensure_ascii=False, indent=1), encoding="utf-8")
    (folder / "metadata.json").write_text(json.dumps({
        "scenario": name, "language": "ar", "dialect": "Palestinian Arabic (script)",
        "topic": spec["topic"], "topic_en": spec["topic_en"], "data_classification": "synthetic",
        "data_type": "SYNTHETIC dialogue written for the project. Not a recording of real people, not a real "
                     "patient, no real person's data.",
        "audio_status": "no audio yet", "recording_source": None, "speakers": spec["speakers"],
        "voice_roles": spec["roles"], "turns": len(spec["turns"]), "words": words,
        "reference_status": "the script given to the synthesizer, turn by turn",
        "clinical_review": "not reviewed by a clinician or an independent native speaker",
        "disclaimer": "Doses and plans are illustrative test content for transcription evaluation, not medical advice.",
        "created": today, "created_by": "transcription/prepare_arabic_long_scenarios.py",
    }, ensure_ascii=False, indent=1), encoding="utf-8")
    return {**summary, "expected": expected}


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--out-root", type=Path, default=DEFAULT_OUT)
    p.add_argument("--expected-out", type=Path, default=EXPECTED_OUT)
    p.add_argument("--dry-run", action="store_true", help="validate the annotations only")
    a = p.parse_args(argv)
    if not a.dry_run and a.expected_out.exists():
        raise SystemExit(f"refusing to overwrite {a.expected_out}")
    expected = {"_description": "Expected guardrail polarity per reference turn (1-based line of ground_truth.txt). "
                                "Written from the scripts BEFORE guardrails 0.5.0 or any ASR ran on them: held-out "
                                "test. 'value:any' / 'value:<category>' = a critical value in that turn; "
                                "'allergy' = an allergy warning in that turn."}
    for name, spec in SCENARIOS.items():
        r = build(name, spec, a.out_root, a.dry_run)
        expected[f"arabic_synthetic/{name}"] = r.pop("expected", None) or build_expected(name, spec)
        print(json.dumps(r, ensure_ascii=False))
    if not a.dry_run:
        a.expected_out.parent.mkdir(parents=True, exist_ok=True)
        a.expected_out.write_text(json.dumps(expected, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
