"""Closed vocabulary of medication names a patient may report an allergy to.

Copied (not imported) from the ``medication`` entries of Person 1's
``transcription/medical_lexicon.json`` 0.4.0, plus the sulfa drug class used in
the synthetic scripts. A word outside this table is never treated as a drug:
the draft is held instead. Each row is one substance or product; Arabic names
are listed without the article "ال".
"""

MEDICATIONS: tuple[tuple[str, ...], ...] = (
    ("ميتفورمين", "متفورمين", "ميتفورمن", "جلوكوفاج", "غلوكوفاج", "metformin", "glucophage", "מטפורמין", "גלוקופאג'"),
    ("أملوديبين", "املودبين", "نورفاسك", "amlodipine", "norvasc", "אמלודיפין", "נורבסק"),
    ("أميلوريد", "اميلورايد", "amiloride", "אמילוריד"),
    ("أتورفاستاتين", "اتورفستاتين", "ليبيتور", "atorvastatin", "lipitor", "אטורבסטטין", "ליפיטור"),
    ("سيمفاستاتين", "سمفاستاتين", "simvastatin", "zocor", "סימבסטטין"),
    ("أسبرين", "اسبيرين", "ميكروبيرين", "aspirin", "micropirin", "אספירין", "מיקרופירין"),
    ("كلوبيدوجريل", "كلوبيدوغريل", "بلافيكس", "clopidogrel", "plavix", "קלופידוגרל", "פלביקס"),
    ("إنالابريل", "انالبريل", "enalapril", "אנלפריל"),
    ("راميبريل", "تريتاس", "ramipril", "tritace", "רמיפריל", "טריטייס"),
    ("لوسارتان", "لوزارتان", "losartan", "cozaar", "לוסרטן"),
    ("بيسوبرولول", "بسوبرولول", "كونكور", "bisoprolol", "concor", "ביסופרולול", "קונקור"),
    ("أتينولول", "اتنولول", "atenolol", "אטנולול"),
    ("فوروسيميد", "فيوروسيمايد", "لازكس", "فوسيد", "furosemide", "lasix", "fusid", "פורוסמיד", "פוסיד"),
    ("هيدروكلوروثيازيد", "hydrochlorothiazide", "hctz", "הידרוכלורותיאזיד"),
    ("هيدرالازين", "hydralazine", "הידרלזין"),
    ("هيدروكسيزين", "hydroxyzine", "הידרוקסיזין"),
    ("ليفوثيروكسين", "التروكسين", "يوثيروكس", "levothyroxine", "eltroxin", "euthyrox", "לבותירוקסין", "אלטרוקסין"),
    ("إنسولين", "insulin", "אינסולין"),
    ("جليكلازيد", "غليكلازيد", "دياميكرون", "gliclazide", "diamicron", "גליקלזיד", "דיאמיקרון"),
    ("إمباغليفلوزين", "امباجليفلوزين", "جارديانس", "empagliflozin", "jardiance", "אמפגליפלוזין", "ג'רדיאנס"),
    ("سيتاغليبتين", "سيتاجليبتين", "جانوفيا", "sitagliptin", "januvia", "סיטגליפטין", "ג'נוביה"),
    ("أوميبرازول", "لوسيك", "omeprazole", "losec", "אומפרזול", "לוסק"),
    ("بانتوبرازول", "كونترولوك", "pantoprazole", "controloc", "פנטופרזול"),
    ("باراسيتامول", "أكامول", "بنادول", "paracetamol", "acetaminophen", "acamol", "panadol", "פרצטמול", "אקמול"),
    ("إيبوبروفين", "أدفيل", "نوروفين", "ibuprofen", "advil", "nurofen", "איבופרופן", "אדוויל", "נורופן"),
    ("ديبيرون", "أوبتالجين", "ميتاميزول", "dipyrone", "metamizole", "optalgin", "דיפירון", "אופטלגין"),
    ("بنسلين", "بنيسيلين", "بنسيلين", "penicillin", "פניצילין"),
    ("أموكسيسيلين", "اموكسيسلين", "موكسيبين", "amoxicillin", "moxypen", "אמוקסיצילין", "מוקסיפן"),
    ("أوغمنتين", "اوجمنتين", "amoxicillin-clavulanate", "augmentin", "co-amoxiclav", "אוגמנטין"),
    ("أزيثرومايسين", "زيثروماكس", "azithromycin", "zithromax", "אזיתרומיצין"),
    ("سيبروفلوكساسين", "سيبرو", "ciprofloxacin", "cipro", "ציפרופלוקסצין"),
    ("سيفالكسين", "سيفاليكسين", "cephalexin", "cefalexin", "צפלקסין"),
    ("ميترونيدازول", "مترونيدازول", "فلاجيل", "metronidazole", "flagyl", "מטרונידזול", "פלג'יל"),
    ("سالبوتامول", "فنتولين", "فينتولين", "salbutamol", "albuterol", "ventolin", "סלבוטמול", "ונטולין"),
    ("بريدنيزون", "بريدنيسون", "prednisone", "פרדניזון"),
    ("وارفارين", "كومادين", "warfarin", "coumadin", "וורפרין", "קומדין"),
    ("فيتامين دي", "فيتامين د", "فيتامين دال", "vitamin d", "vitamin d3", "ויטמין די", "ויטמין d"),
    ("فيتامين بي 12", "فيتامين ب12", "فيتامين بي12", "فيتامين ب 12", "vitamin b12", "b12", "ויטמין b12"),
    ("حمض الفوليك", "فوليك اسيد", "فوليك", "folic acid", "חומצה פולית"),
    ("حبوب حديد", "حبات حديد", "دوا حديد", "iron supplement", "iron tablets", "תוסף ברזל"),
    ("سلفا", "أدوية السلفا", "sulfa", "sulfa drugs", "סולפה"),
)

# Possible mishearings that are also ordinary words ("السلفة" is a loan). Never a
# drug in a claim or acknowledgment: they only hold a draft that reports the drug.
HOLD_ONLY_SPELLINGS: dict[str, str] = {"سلفه": "سلفا"}
