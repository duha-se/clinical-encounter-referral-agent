/** Entirely synthetic content for the UI preview. No real patient, doctor or guideline. */
import type { Section, Segment } from '../domain/types'
import type { Lang } from '../i18n/translations'

export const demoVisit = { date: new Date(Date.UTC(2026, 11, 28)), doctorId: 'D-4173' }

const segmentText: Record<Lang, string[]> = {
  ar: [
    'ما الذي أتى بك اليوم؟',
    'أشعر بألم في الركبة اليمنى منذ حوالي شهرين، خصوصًا عند المشي أو صعود الدرج.',
    'هل تعرضت لإصابة مؤخرًا؟ وهل هناك ما يخفف الألم؟',
    'لم أتعرض لإصابة مؤخرًا، والألم يظهر مع الجهد ويخف عند الراحة.',
    'أفحص الركبة الآن ولا أرى أي تورم.',
    'حسنًا، شكرًا. هل ستشرح لي الخطوات التالية لاحقًا؟',
  ],
  he: [
    'מה הביא אותך היום?',
    'יש לי כאב בברך ימין כבר כחודשיים, בעיקר בהליכה או בעלייה במדרגות.',
    'הייתה לך חבלה לאחרונה? יש משהו שמקל על הכאב?',
    'לא הייתה לי חבלה לאחרונה. הכאב מופיע במאמץ ונרגע במנוחה.',
    'אני בודק את הברך עכשיו ולא רואה נפיחות.',
    'בסדר, תודה. תסביר לי את הצעדים הבאים אחר כך?',
  ],
  en: [
    'What brings you in today?',
    'I have had pain in my right knee for about two months, especially when walking or climbing stairs.',
    'Any recent injury? Does anything ease the pain?',
    'I have not had a recent injury. The pain comes with effort and eases with rest.',
    'I am examining the knee now and I do not see any swelling.',
    'Okay, thank you. Will you explain the next steps later?',
  ],
}

const timing: { start: number; end: number; speaker: 'patient' | 'doctor'; confidence: number }[] = [
  { start: 2, end: 6, speaker: 'doctor', confidence: 0.97 },
  { start: 9, end: 19, speaker: 'patient', confidence: 0.94 },
  { start: 21, end: 27, speaker: 'doctor', confidence: 0.96 },
  { start: 29, end: 38, speaker: 'patient', confidence: 0.92 },
  { start: 41, end: 47, speaker: 'doctor', confidence: 0.95 },
  { start: 52, end: 58, speaker: 'patient', confidence: 0.48 }, // synthetic: needs review
]

export function demoSegments(lang: Lang): Segment[] {
  return timing.map((t, i) => ({ id: i + 1, text: segmentText[lang][i], lang, corrected: false, ...t }))
}

/** [complaint, history, observation, suggestion, reference]. Arabic is a translated sample only. */
const noteText: Record<Lang, [string, string, string, string, string]> = {
  ar: [
    'ألم في الركبة اليمنى منذ حوالي شهرين، يزداد مع المشي أو صعود الدرج ويخف مع الراحة.',
    'يذكر المريض عدم وجود إصابة حديثة.',
    'لا يُلاحظ تورم في الركبة عند الفحص.',
    'يُقترح توثيق ما إذا جُرّب أي دواء لتسكين الألم.',
    'قائمة تحقق تجريبية مصطنعة، البند 1 (ليست إرشادًا سريريًا)',
  ],
  he: [
    'כאב בברך ימין כחודשיים, מחמיר בהליכה או בעלייה במדרגות ומוקל במנוחה.',
    'לדברי המטופל, לא הייתה חבלה לאחרונה.',
    'בבדיקה לא נצפתה נפיחות בברך.',
    'מוצע לתעד אם נוסתה תרופה כלשהי להקלת הכאב.',
    'רשימת בדיקה סינתטית להדגמה, פריט 1 (אינה הנחיה קלינית)',
  ],
  en: [
    'Right knee pain for about two months, worse with walking or climbing stairs and eased by rest.',
    'Patient reports no recent injury.',
    'No swelling seen on examination of the knee.',
    'Consider documenting whether any pain medication has been tried.',
    'Synthetic demo checklist, item 1 (not a clinical guideline)',
  ],
}

export function demoSections(lang: Lang): Section[] {
  const [complaint, history, observation, suggestion, reference] = noteText[lang]
  return [
    { name: 'chief_complaint', statements: [{ id: 1, kind: 'patient_statement', text: complaint, source_ids: [2, 4] }] },
    { name: 'history', statements: [{ id: 2, kind: 'patient_statement', text: history, source_ids: [4] }] },
    { name: 'assessment', statements: [{ id: 3, kind: 'doctor_statement', text: observation, source_ids: [5] }] },
    {
      name: 'plan',
      statements: [{ id: 4, kind: 'suggestion', text: suggestion, source_ids: [], references: [reference], review_status: 'pending' }],
    },
  ]
}
