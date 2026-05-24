from __future__ import annotations

import json
import logging
import re
import urllib.parse
import urllib.request
from difflib import SequenceMatcher
from functools import lru_cache


logger = logging.getLogger(__name__)

RXNAV_BASE_URL = "https://rxnav.nlm.nih.gov/REST"
OPENFDA_LABEL_URL = "https://api.fda.gov/drug/label.json"
TIMEOUT_SECONDS = 6

LOCAL_NAME_ALIASES = {
    "амоксиклав": "amoxicillin clavulanate",
    "amoksiklav": "amoxicillin clavulanate",
    "amoxiclav": "amoxicillin clavulanate",
    "амоксициллин": "amoxicillin",
    "amoksitsillin": "amoxicillin",
    "amoxicillin": "amoxicillin",
    "аугментин": "amoxicillin clavulanate",
    "augmentin": "amoxicillin clavulanate",
    "азитромицин": "azithromycin",
    "azitromitsin": "azithromycin",
    "azithromycin": "azithromycin",
    "azitrox": "azithromycin",
    "сумамед": "azithromycin",
    "омепразол": "omeprazole",
    "omeprazol": "omeprazole",
    "omeprazole": "omeprazole",
    "diklofenak": "diclofenac",
    "diclofenac": "diclofenac",
    "диклофенак": "diclofenac",
    "naproksen": "naproxen",
    "naproxen": "naproxen",
    "напроксен": "naproxen",
    "varfarin": "warfarin",
    "warfarin": "warfarin",
    "варфарин": "warfarin",
    "klopidogrel": "clopidogrel",
    "clopidogrel": "clopidogrel",
    "клопидогрел": "clopidogrel",
    "suprastin": "chloropyramine",
    "супрастин": "chloropyramine",
    "loratadin": "loratadine",
    "loratadine": "loratadine",
    "cetirizin": "cetirizine",
    "cetirizine": "cetirizine",
    "xarelto": "rivaroxaban",
    "rivaroksaban": "rivaroxaban",
    "rivaroxaban": "rivaroxaban",
    "ксарелто": "rivaroxaban",
    "eliquis": "apixaban",
    "apiksaban": "apixaban",
    "apixaban": "apixaban",
    "эликвис": "apixaban",
    "pradaxa": "dabigatran",
    "pradaksa": "dabigatran",
    "dabigatran": "dabigatran",
    "прадакса": "dabigatran",
    "дабигатран": "dabigatran",
    "paratsetamol": "acetaminophen",
    "parasetamol": "acetaminophen",
    "paracetamol": "acetaminophen",
    "парацетамол": "acetaminophen",
    "ибупрофен": "ibuprofen",
    "rifampitsin": "rifampicin",
    "rifampitsyn": "rifampicin",
    "рифампицин": "rifampicin",
    "izoniazid": "isoniazid",
    "izoniazit": "isoniazid",
    "изониазид": "isoniazid",
    "pirazinamid": "pyrazinamide",
    "пиразинамид": "pyrazinamide",
    "ibuprofen": "ibuprofen",
    "ибуфен": "ibuprofen",
    "aspirin": "aspirin",
    "аспирин": "aspirin",
    "alendronat": "alendronate",
    "alendronate": "alendronate",
    "алендронат": "alendronate",
    "fosamax": "alendronate",
    "kaltsiy": "calcium carbonate",
    "кальций": "calcium carbonate",
    "calcium": "calcium carbonate",
    "calcium carbonate": "calcium carbonate",
    "tums": "calcium carbonate",
    "temir": "ferrous sulfate",
    "железо": "ferrous sulfate",
    "iron": "ferrous sulfate",
    "ferrous sulfate": "ferrous sulfate",
    "levotiroksin": "levothyroxine",
    "левотироксин": "levothyroxine",
    "levothyroxine": "levothyroxine",
    "euthyrox": "levothyroxine",
    "eutiroks": "levothyroxine",
    "эутирокс": "levothyroxine",
    "cipro": "ciprofloxacin",
    "ciprofloxacin": "ciprofloxacin",
    "siprofloksatsin": "ciprofloxacin",
    "ципрофлоксацин": "ciprofloxacin",
    "doxycycline": "doxycycline",
    "doksitsiklin": "doxycycline",
    "доксициклин": "doxycycline",
    "tetracycline": "tetracycline",
    "тетрациклин": "tetracycline",
    "antacid": "antacid",
    "antatsid": "antacid",
    "антацид": "antacid",
    "sucralfate": "sucralfate",
    "sukralfat": "sucralfate",
    "сукральфат": "sucralfate",
    "zinc": "zinc",
    "rux": "zinc",
    "цинк": "zinc",
    "magnesium": "magnesium",
    "магний": "magnesium",
    "metformin": "metformin",
    "метформин": "metformin",
    "insulin": "insulin",
    "инсулин": "insulin",
    "simvastatin": "simvastatin",
    "симвастатин": "simvastatin",
    "zocor": "simvastatin",
    "atorvastatin": "atorvastatin",
    "аторвастатин": "atorvastatin",
    "lipitor": "atorvastatin",
    "lovastatin": "lovastatin",
    "ловастатин": "lovastatin",
    "clarithromycin": "clarithromycin",
    "klaritromitsin": "clarithromycin",
    "кларитромицин": "clarithromycin",
    "erythromycin": "erythromycin",
    "eritromitsin": "erythromycin",
    "эритромицин": "erythromycin",
    "lisinopril": "lisinopril",
    "лизиноприл": "lisinopril",
    "enalapril": "enalapril",
    "эналаприл": "enalapril",
    "losartan": "losartan",
    "лозартан": "losartan",
    "valsartan": "valsartan",
    "валсартан": "valsartan",
    "spironolactone": "spironolactone",
    "spironolakton": "spironolactone",
    "спиронолактон": "spironolactone",
    "kaliy": "potassium chloride",
    "калий": "potassium chloride",
    "potassium": "potassium chloride",
    "potassium chloride": "potassium chloride",
    "kaliy xlorid": "potassium chloride",
    "калия хлорид": "potassium chloride",
    "gidroxlorotiazid": "hydrochlorothiazide",
    "гидрохлоротиазид": "hydrochlorothiazide",
    "hydrochlorothiazide": "hydrochlorothiazide",
    "furosemid": "furosemide",
    "фуросемид": "furosemide",
    "furosemide": "furosemide",
    "metronidazol": "metronidazole",
    "метронидазол": "metronidazole",
    "metronidazole": "metronidazole",
    "flagyl": "metronidazole",
    "флагил": "metronidazole",
    "kontratseptiv": "ethinyl estradiol",
    "oral contraceptive": "ethinyl estradiol",
    "birth control": "ethinyl estradiol",
    "ethinyl estradiol": "ethinyl estradiol",
    "etinil estradiol": "ethinyl estradiol",
    "levonorgestrel": "levonorgestrel",
    # Common CIS/Uzbekistan brand and transliteration variants.
    "panadol": "acetaminophen",
    "панадол": "acetaminophen",
    "tylenol": "acetaminophen",
    "тайленол": "acetaminophen",
    "teraflu": "teraflu",
    "theraflu": "teraflu",
    "терафлю": "teraflu",
    "coldrex": "coldrex",
    "колдрекс": "coldrex",
    "fervex": "fervex",
    "фервекс": "fervex",
    "antigrippin": "antigrippin",
    "антигриппин": "antigrippin",
    "rinza": "rinza",
    "ринза": "rinza",
    "citramon": "citramon",
    "tsitramon": "citramon",
    "цитрамон": "citramon",
    "nurofen": "ibuprofen",
    "нурофен": "ibuprofen",
    "brufen": "ibuprofen",
    "бруфен": "ibuprofen",
    "no shpa": "drotaverine",
    "no-shpa": "drotaverine",
    "noshpa": "drotaverine",
    "но шпа": "drotaverine",
    "но-шпа": "drotaverine",
    "ношпа": "drotaverine",
    "drotaverin": "drotaverine",
    "drotaverine": "drotaverine",
    "дротаверин": "drotaverine",
    "analgin": "metamizole",
    "анальгин": "metamizole",
    "metamizol": "metamizole",
    "metamizole": "metamizole",
    "метамизол": "metamizole",
    "dipyrone": "metamizole",
    "димедрол": "diphenhydramine",
    "diphenhydramine": "diphenhydramine",
    "ceftriaxone": "ceftriaxone",
    "seftriakson": "ceftriaxone",
    "цефтриаксон": "ceftriaxone",
    "rocephin": "ceftriaxone",
    "роцефин": "ceftriaxone",
    "cefixime": "cefixime",
    "sefiksim": "cefixime",
    "цефиксим": "cefixime",
    "suprax": "cefixime",
    "супракс": "cefixime",
    "cefazolin": "cefazolin",
    "sefazolin": "cefazolin",
    "цефазолин": "cefazolin",
    "amoxil": "amoxicillin",
    "амоксил": "amoxicillin",
    "flemoxin": "amoxicillin",
    "флемоксин": "amoxicillin",
    "clavam": "amoxicillin clavulanate",
    "клавам": "amoxicillin clavulanate",
    "omep": "omeprazole",
    "omez": "omeprazole",
    "омез": "omeprazole",
    "pantoprazole": "pantoprazole",
    "pantoprazol": "pantoprazole",
    "пантопразол": "pantoprazole",
    "nolpaza": "pantoprazole",
    "нольпаза": "pantoprazole",
    "siofor": "metformin",
    "сиофор": "metformin",
    "glucophage": "metformin",
    "glyukofaj": "metformin",
    "глюкофаж": "metformin",
    "cardiomagnyl": "aspirin",
    "kardiomagnil": "aspirin",
    "кардиомагнил": "aspirin",
    "thrombo ass": "aspirin",
    "trombo ass": "aspirin",
    "тромбо асс": "aspirin",
    "acecardol": "aspirin",
    "ацекардол": "aspirin",
    "amlodipine": "amlodipine",
    "amlodipin": "amlodipine",
    "амлодипин": "amlodipine",
    "norvasc": "amlodipine",
    "норваск": "amlodipine",
    "captopril": "captopril",
    "kaptopril": "captopril",
    "каптоприл": "captopril",
    "bisoprolol": "bisoprolol",
    "бисопролол": "bisoprolol",
    "concor": "bisoprolol",
    "конкор": "bisoprolol",
    "metoprolol": "metoprolol",
    "метопролол": "metoprolol",
    "carvedilol": "carvedilol",
    "karvedilol": "carvedilol",
    "карведилол": "carvedilol",
    "rosuvastatin": "rosuvastatin",
    "rozuvastatin": "rosuvastatin",
    "розувастатин": "rosuvastatin",
    "crestor": "rosuvastatin",
    "крестор": "rosuvastatin",
    "l thyroxine": "levothyroxine",
    "l-tiroksin": "levothyroxine",
    "l tiroksin": "levothyroxine",
    "l тироксин": "levothyroxine",
    "л тироксин": "levothyroxine",
    "cetrin": "cetirizine",
    "цетрин": "cetirizine",
    "zyrtec": "cetirizine",
    "zirtek": "cetirizine",
    "зиртек": "cetirizine",
    "claritin": "loratadine",
    "klaritin": "loratadine",
    "кларитин": "loratadine",
    "ambroxol": "ambroxol",
    "ambroksol": "ambroxol",
    "амброксол": "ambroxol",
    "lazolvan": "ambroxol",
    "лазолван": "ambroxol",
}

LOCAL_DRUG_PROFILES = {
    "acetaminophen": {"rxcui": "161", "name": "acetaminophen", "term_type": "IN"},
    "alendronate": {"rxcui": "46041", "name": "alendronate", "term_type": "IN"},
    "amoxicillin": {"rxcui": "723", "name": "amoxicillin", "term_type": "IN"},
    "amoxicillin clavulanate": {"rxcui": "19711", "name": "amoxicillin / clavulanate", "term_type": "MIN"},
    "apixaban": {"rxcui": "1364430", "name": "apixaban", "term_type": "IN"},
    "aspirin": {"rxcui": "1191", "name": "aspirin", "term_type": "IN"},
    "azithromycin": {"rxcui": "18631", "name": "azithromycin", "term_type": "IN"},
    "calcium carbonate": {"rxcui": "1897", "name": "calcium carbonate", "term_type": "IN"},
    "cetirizine": {"rxcui": "20610", "name": "cetirizine", "term_type": "IN"},
    "chloropyramine": {"rxcui": "20861", "name": "chloropyramine", "term_type": "IN"},
    "ciprofloxacin": {"rxcui": "2551", "name": "ciprofloxacin", "term_type": "IN"},
    "clopidogrel": {"rxcui": "32968", "name": "clopidogrel", "term_type": "IN"},
    "dabigatran": {"rxcui": "1546356", "name": "dabigatran", "term_type": "IN"},
    "diclofenac": {"rxcui": "3355", "name": "diclofenac", "term_type": "IN"},
    "doxycycline": {"rxcui": "3640", "name": "doxycycline", "term_type": "IN"},
    "ferrous sulfate": {"rxcui": "24947", "name": "ferrous sulfate", "term_type": "IN"},
    "ibuprofen": {"rxcui": "5640", "name": "ibuprofen", "term_type": "IN"},
    "insulin": {"rxcui": "5856", "name": "insulin", "term_type": "IN"},
    "isoniazid": {"rxcui": "6038", "name": "isoniazid", "term_type": "IN"},
    "levothyroxine": {"rxcui": "10582", "name": "levothyroxine", "term_type": "IN"},
    "loratadine": {"rxcui": "28889", "name": "loratadine", "term_type": "IN"},
    "metformin": {"rxcui": "6809", "name": "metformin", "term_type": "IN"},
    "metronidazole": {"rxcui": "6922", "name": "metronidazole", "term_type": "IN"},
    "naproxen": {"rxcui": "7258", "name": "naproxen", "term_type": "IN"},
    "omeprazole": {"rxcui": "7646", "name": "omeprazole", "term_type": "IN"},
    "pyrazinamide": {"rxcui": "8987", "name": "pyrazinamide", "term_type": "IN"},
    "rifampicin": {"rxcui": "9384", "name": "rifampin", "term_type": "IN"},
    "rifampin": {"rxcui": "9384", "name": "rifampin", "term_type": "IN"},
    "rivaroxaban": {"rxcui": "1114195", "name": "rivaroxaban", "term_type": "IN"},
    "simvastatin": {"rxcui": "36567", "name": "simvastatin", "term_type": "IN"},
    "atorvastatin": {"rxcui": "83367", "name": "atorvastatin", "term_type": "IN"},
    "lovastatin": {"rxcui": "6472", "name": "lovastatin", "term_type": "IN"},
    "clarithromycin": {"rxcui": "21212", "name": "clarithromycin", "term_type": "IN"},
    "erythromycin": {"rxcui": "4053", "name": "erythromycin", "term_type": "IN"},
    "pantoprazole": {"rxcui": "40790", "name": "pantoprazole", "term_type": "IN"},
    "lisinopril": {"rxcui": "29046", "name": "lisinopril", "term_type": "IN"},
    "enalapril": {"rxcui": "3827", "name": "enalapril", "term_type": "IN"},
    "amlodipine": {"rxcui": "17767", "name": "amlodipine", "term_type": "IN"},
    "captopril": {"rxcui": "1998", "name": "captopril", "term_type": "IN"},
    "bisoprolol": {"rxcui": "19484", "name": "bisoprolol", "term_type": "IN"},
    "metoprolol": {"rxcui": "6918", "name": "metoprolol", "term_type": "IN"},
    "carvedilol": {"rxcui": "20352", "name": "carvedilol", "term_type": "IN"},
    "losartan": {"rxcui": "52175", "name": "losartan", "term_type": "IN"},
    "valsartan": {"rxcui": "69749", "name": "valsartan", "term_type": "IN"},
    "spironolactone": {"rxcui": "9997", "name": "spironolactone", "term_type": "IN"},
    "potassium chloride": {"rxcui": "8591", "name": "potassium chloride", "term_type": "IN"},
    "hydrochlorothiazide": {"rxcui": "5487", "name": "hydrochlorothiazide", "term_type": "IN"},
    "furosemide": {"rxcui": "4603", "name": "furosemide", "term_type": "IN"},
    "rosuvastatin": {"rxcui": "301542", "name": "rosuvastatin", "term_type": "IN"},
    "ceftriaxone": {"rxcui": "2193", "name": "ceftriaxone", "term_type": "IN"},
    "cefixime": {"rxcui": "25033", "name": "cefixime", "term_type": "IN"},
    "cefazolin": {"rxcui": "2180", "name": "cefazolin", "term_type": "IN"},
    "diphenhydramine": {"rxcui": "3498", "name": "diphenhydramine", "term_type": "IN"},
    "drotaverine": {"rxcui": None, "name": "drotaverine", "term_type": "LOCAL"},
    "metamizole": {"rxcui": None, "name": "metamizole", "term_type": "LOCAL"},
    "ambroxol": {"rxcui": None, "name": "ambroxol", "term_type": "LOCAL"},
    "teraflu": {
        "rxcui": None,
        "name": "teraflu",
        "term_type": "LOCAL_BRAND",
        "ingredients": [
            {"rxcui": "161", "name": "acetaminophen"},
            {"rxcui": None, "name": "phenylephrine"},
            {"rxcui": None, "name": "pheniramine"},
        ],
    },
    "coldrex": {
        "rxcui": None,
        "name": "coldrex",
        "term_type": "LOCAL_BRAND",
        "ingredients": [
            {"rxcui": "161", "name": "acetaminophen"},
            {"rxcui": None, "name": "phenylephrine"},
            {"rxcui": None, "name": "caffeine"},
        ],
    },
    "fervex": {
        "rxcui": None,
        "name": "fervex",
        "term_type": "LOCAL_BRAND",
        "ingredients": [
            {"rxcui": "161", "name": "acetaminophen"},
            {"rxcui": None, "name": "pheniramine"},
            {"rxcui": None, "name": "ascorbic acid"},
        ],
    },
    "antigrippin": {
        "rxcui": None,
        "name": "antigrippin",
        "term_type": "LOCAL_BRAND",
        "ingredients": [
            {"rxcui": "161", "name": "acetaminophen"},
            {"rxcui": None, "name": "chlorpheniramine"},
            {"rxcui": None, "name": "ascorbic acid"},
        ],
    },
    "rinza": {
        "rxcui": None,
        "name": "rinza",
        "term_type": "LOCAL_BRAND",
        "ingredients": [
            {"rxcui": "161", "name": "acetaminophen"},
            {"rxcui": None, "name": "phenylephrine"},
            {"rxcui": None, "name": "chlorpheniramine"},
            {"rxcui": None, "name": "caffeine"},
        ],
    },
    "citramon": {
        "rxcui": None,
        "name": "citramon",
        "term_type": "LOCAL_BRAND",
        "ingredients": [
            {"rxcui": "161", "name": "acetaminophen"},
            {"rxcui": "1191", "name": "aspirin"},
            {"rxcui": None, "name": "caffeine"},
        ],
    },
    "ethinyl estradiol": {"rxcui": "4124", "name": "ethinyl estradiol", "term_type": "IN"},
    "levonorgestrel": {"rxcui": "6373", "name": "levonorgestrel", "term_type": "IN"},
    "sucralfate": {"rxcui": "10156", "name": "sucralfate", "term_type": "IN"},
    "tetracycline": {"rxcui": "10395", "name": "tetracycline", "term_type": "IN"},
    "warfarin": {"rxcui": "11289", "name": "warfarin", "term_type": "IN"},
}

LOCAL_DAILY_DOSE_RULES = {
    "acetaminophen": {
        "review_at_mg": 3000,
        "caution_at_mg": 4000,
        "review_message": "Kunlik acetaminophen/paratsetamol miqdori yuqoriroq zonaga yaqin. Boshqa sovuq-qotishma dorilarida ham shu modda bor-yo'qligini tekshiring.",
        "caution_message": "Kunlik acetaminophen/paratsetamol miqdori 4000mg dan yuqori ko'rinyapti. Bu jigar xavfi bo'yicha shifokor/farmatsevt bilan zudlik bilan tekshirilishi kerak.",
    },
    "ibuprofen": {
        "review_at_mg": 1200,
        "caution_at_mg": 3200,
        "review_message": "Kunlik ibuprofen miqdori OTC chegaradan yuqori bo'lishi mumkin. Agar bu retsept bo'lmasa, shifokor/farmatsevt bilan tasdiqlang.",
        "caution_message": "Kunlik ibuprofen miqdori juda yuqori zonada ko'rinyapti. Oshqozon/qon ketish/buyrak xavfi bo'yicha shifokor/farmatsevt bilan tekshiring.",
    },
}

LOCAL_ADMINISTRATION_RULES = {
    "acetaminophen": {
        "meal_timing": "with_or_without_food",
        "timing_message": "Acetaminophen/paratsetamol odatda ovqat bilan yoki ovqatsiz ichilishi mumkin; asosiy xavf boshqa dorilarda ham shu faol modda takrorlanishi.",
        "timing_suggestions": [
            "Sovuq-qotishma yoki og'riq qoldiruvchi boshqa dorilar tarkibida acetaminophen/paratsetamol bor-yo'qligini tekshiring.",
        ],
        "doctor_question": "Acetaminophen/paratsetamolni boshqa og'riq qoldiruvchi yoki shamollash dorilari bilan takrorlab yubormayapmanmi?",
    },
    "ibuprofen": {
        "meal_timing": "with_food_if_upset_stomach",
        "timing_message": "Ibuprofen oshqozon bezovta qilsa ovqat yoki sut bilan ichilishi labelda ko'rsatiladi; oshqozon/qon ketish xavfini kuzatish kerak.",
        "timing_suggestions": [
            "Oshqozon og'rig'i, qora najas, qon qusish yoki kuchli holsizlik bo'lsa shifokorga murojaat qiling.",
            "Aspirin, qon suyultiruvchi yoki boshqa NSAID bilan birga ichishdan oldin farmatsevt/shifokor bilan tasdiqlang.",
        ],
        "doctor_question": "Ibuprofenni mening oshqozon, buyrak, qon bosimi yoki aspirin/qon suyultiruvchi dorilarim bilan ichish xavfsizmi?",
    },
    "metformin": {
        "meal_timing": "with_meals",
        "timing_message": "Metformin labelda oshqozon bezovtaligini kamaytirish uchun ovqat bilan ichilishi ko'rsatiladi.",
        "timing_suggestions": [
            "Metformin vaqtini nonushta/kechki ovqat kabi barqaror ovqatlanish odatiga bog'lang.",
            "Insulin yoki sulfonilurea bilan birga bo'lsa, qand tushib ketish belgilarini shifokor aytgan reja bo'yicha kuzating.",
        ],
        "doctor_question": "Metformin vaqtlarini ovqatlarim bilan qanday bog'lashim kerak?",
    },
    "rifampin": {
        "meal_timing": "empty_stomach",
        "timing_message": "Rifampin labelda ovqatdan 1 soat oldin yoki 2 soat keyin, to'liq stakan suv bilan ichilishi ko'rsatiladi.",
        "timing_suggestions": [
            "Rifampin vaqtini ovqat va boshqa dorilar jadvali bilan shifokor/farmatsevtga tekshirtiring.",
            "Rifampin ko'p dorilar bilan ta'sirlashishi mumkin; yangi dori qo'shishdan oldin albatta ayting.",
        ],
        "doctor_question": "Rifampinni ovqatdan 1 soat oldin yoki 2 soat keyin ichish mening jadvalimga qanday mos tushadi?",
    },
    "isoniazid": {
        "meal_timing": "verify_empty_stomach",
        "timing_message": "Isoniazid uchun ovqat bilan bog'liq tartibni retsept va shifokor ko'rsatmasi bo'yicha tasdiqlash kerak; jigar belgilarini kuzatish muhim.",
        "timing_suggestions": [
            "Sariqlik, kuchli holsizlik, qorin og'rig'i yoki ko'ngil aynishi kuchaysa shifokorga xabar bering.",
            "Spirtli ichimlik va boshqa jigar xavfi bo'lgan dorilar haqida shifokorga ayting.",
        ],
        "doctor_question": "Isoniazidni ovqat bilanmi yoki ovqatsizmi ichishim kerak va jigar monitoringi qanday bo'ladi?",
    },
    "levothyroxine": {
        "meal_timing": "empty_stomach",
        "timing_message": "Levothyroxine odatda och qoringa, nonushtadan 30-60 daqiqa oldin ichiladi; calcium yoki iron bilan 4 soat interval kerak bo'lishi mumkin.",
        "timing_suggestions": [
            "Calcium carbonate, iron supplement, antacid yoki mineral qo'shimchalar bilan bir vaqtda ichmang; intervalni farmatsevt bilan tasdiqlang.",
        ],
        "doctor_question": "Levothyroxine va calcium/iron/antacid orasiga necha soat interval qo'yishim kerak?",
    },
    "ciprofloxacin": {
        "meal_timing": "separate_from_minerals",
        "timing_message": "Ciprofloxacin calcium, iron, zinc, antacid, sucralfate yoki ayrim phosphate binderlar bilan bir vaqtda ichilsa so'rilishi pasayishi mumkin.",
        "timing_suggestions": [
            "Ciprofloxatsinni mineral/antacid guruhidan kamida 2 soat oldin yoki 6 soat keyin ichish kerak bo'lishi mumkin.",
        ],
        "doctor_question": "Ciprofloxacin va calcium/iron/antacid orasidagi interval mening jadvalimda to'g'rimi?",
    },
    "alendronate": {
        "meal_timing": "empty_stomach_take_alone",
        "timing_message": "Alendronate odatda kunning birinchi dorisi sifatida oddiy suv bilan, ovqat/ichimlik/boshqa dorilardan kamida 30 daqiqa oldin ichiladi.",
        "timing_suggestions": [
            "Alendronate bilan bir blokda boshqa dori bo'lsa, jadvalni shifokor/farmatsevt bilan tekshiring.",
        ],
        "doctor_question": "Alendronatni boshqa dorilarimdan necha daqiqa oldin ichishim kerak?",
    },
    "metronidazole": {
        "meal_timing": "avoid_alcohol",
        "timing_message": "Metronidazole qabul qilayotganda va kurs tugagandan keyin qisqa muddat alkohol bo'yicha qat'iy ogohlantirishlar bo'lishi mumkin; label/retseptni tasdiqlang.",
        "timing_suggestions": [
            "Spirtli ichimlik, tarkibida alkohol bo'lgan sirop yoki tomchilarni farmatsevt bilan tekshirmasdan ishlatmang.",
        ],
        "doctor_question": "Metronidazole qabul qilayotganda va tugatgandan keyin alkoholni qancha muddat cheklashim kerak?",
    },
    "drotaverine": {
        "meal_timing": "verify",
        "timing_message": "No-shpa/drotaverine uchun ovqat bilan bog'liq tartib retseptga qarab farq qilishi mumkin; qon bosimi dorilari bo'lsa bosh aylanishini kuzating.",
        "timing_suggestions": [
            "Bosh aylanishi, kuchli holsizlik yoki hushdan ketish bo'lsa shifokorga xabar bering.",
            "Qon bosimi dorilari bilan birga ishlatayotgan bo'lsangiz, farmatsevt/shifokor bilan tasdiqlang.",
        ],
        "doctor_question": "No-shpa/drotaverine mening qon bosimi dorilarim bilan birga xavfsizmi?",
    },
    "metamizole": {
        "meal_timing": "verify_short_course",
        "timing_message": "Analgin/metamizole ayrim bozorlarda qon va allergik reaksiyalar xavfi sabab ehtiyotkorlik bilan ishlatiladi; qisqa kurs va aniq sababni shifokor/farmatsevt bilan tasdiqlang.",
        "timing_suggestions": [
            "Toshma, nafas qisilishi, isitma, tomoq og'rig'i yoki noodatiy holsizlik bo'lsa shifokorga murojaat qiling.",
            "Boshqa og'riq qoldiruvchi yoki qon suyultiruvchi dorilar bilan qo'shib ichmang.",
        ],
        "doctor_question": "Analgin/metamizole men uchun xavfsizmi yoki paratsetamol/ibuprofen kabi alternativ kerakmi?",
    },
    "diphenhydramine": {
        "meal_timing": "sedating_verify",
        "timing_message": "Diphenhydramine/Dimedrol uyquchanlik berishi mumkin; keksa bemor, alkohol yoki transport haydash kontekstida ehtiyotkorlik kerak.",
        "timing_suggestions": [
            "Transport haydamang va alkohol bilan qo'shmang.",
            "Kuchli uyquchanlik, chalkashuv yoki yiqilish bo'lsa shifokorga xabar bering.",
        ],
        "doctor_question": "Bu antihistamin o'rniga uyqu bermaydigan alternativ bormi?",
    },
    "chloropyramine": {
        "meal_timing": "sedating_verify",
        "timing_message": "Suprastin/chloropyramine uyquchanlik berishi mumkin; keksa bemor, alkohol yoki transport haydash kontekstida ehtiyotkorlik kerak.",
        "timing_suggestions": [
            "Transport haydamang va alkohol bilan qo'shmang.",
            "Kuchli uyquchanlik, chalkashuv yoki yiqilish bo'lsa shifokorga xabar bering.",
        ],
        "doctor_question": "Suprastin o'rniga uyqu bermaydigan alternativ bormi?",
    },
    "ceftriaxone": {
        "meal_timing": "clinician_administered",
        "timing_message": "Ceftriaxone ko'pincha in'eksiya shaklida shifokor/hodim nazorati bilan qo'llanadi; allergiya tarixi va kurs davomiyligi alohida tasdiqlansin.",
        "timing_suggestions": [
            "Penicillin/cephalosporin allergiyasi bo'lsa albatta oldindan ayting.",
            "Warfarin yoki boshqa qon suyultiruvchi dori bo'lsa monitoringni so'rang.",
        ],
        "doctor_question": "Ceftriaxone uchun allergiya, kurs davomiyligi va boshqa dorilarim bilan monitoring qanday bo'ladi?",
    },
    "cefixime": {
        "meal_timing": "verify_antibiotic_course",
        "timing_message": "Cefixime/Suprax antibiotik kursi shifokor aytgan muddatda ichiladi; allergiya tarixi va boshqa dorilar bilan mosligini tekshiring.",
        "timing_suggestions": [
            "Penicillin/cephalosporin allergiyasi bo'lsa shifokorga ayting.",
            "Kursni o'zingizcha erta to'xtatmang yoki doza oshirmang.",
        ],
        "doctor_question": "Cefixime kursini necha kun ichishim kerak va allergiya tarixim bilan xavfsizmi?",
    },
    "cefazolin": {
        "meal_timing": "clinician_administered",
        "timing_message": "Cefazolin ko'pincha in'eksiya shaklida qo'llanadi; allergiya tarixi va kurs davomiyligi shifokor bilan tasdiqlansin.",
        "timing_suggestions": [
            "Penicillin/cephalosporin allergiyasi bo'lsa albatta oldindan ayting.",
        ],
        "doctor_question": "Cefazolin mening allergiya tarixim va boshqa dorilarim bilan xavfsizmi?",
    },
    "simvastatin": {
        "meal_timing": "verify_interactions",
        "timing_message": "Simvastatin ayrim antibiotiklar bilan birga bo'lsa mushak og'rig'i/rabdomioliz xavfi bo'yicha muhim tekshiruv talab qilishi mumkin.",
        "timing_suggestions": [
            "Clarithromycin yoki erythromycin qo'shilsa, simvastatin rejasi shifokor/farmatsevt bilan qayta tasdiqlansin.",
        ],
        "doctor_question": "Simvastatinni bu antibiotik bilan vaqtincha to'xtatish yoki almashtirish kerakmi?",
    },
    "lovastatin": {
        "meal_timing": "verify_interactions",
        "timing_message": "Lovastatin ayrim antibiotiklar bilan birga bo'lsa mushak og'rig'i/rabdomioliz xavfi bo'yicha muhim tekshiruv talab qilishi mumkin.",
        "timing_suggestions": [
            "Clarithromycin yoki erythromycin qo'shilsa, lovastatin rejasi shifokor/farmatsevt bilan qayta tasdiqlansin.",
        ],
        "doctor_question": "Lovastatinni bu antibiotik bilan vaqtincha to'xtatish yoki almashtirish kerakmi?",
    },
    "atorvastatin": {
        "meal_timing": "verify_interactions",
        "timing_message": "Atorvastatin ayrim antibiotiklar bilan birga bo'lsa mushak belgilarini kuzatish va doza/reja tekshiruvi kerak bo'lishi mumkin.",
        "timing_suggestions": [
            "Yangi antibiotik qo'shilsa, mushak og'rig'i, kuchsizlik yoki siydik rangi o'zgarishini shifokorga ayting.",
        ],
        "doctor_question": "Atorvastatin bilan bu antibiotik birga xavfsizmi yoki doza/reja o'zgaradimi?",
    },
    "rosuvastatin": {
        "meal_timing": "verify_interactions",
        "timing_message": "Rosuvastatin qabul qilayotganda yangi antibiotik/dori qo'shilsa mushak belgilarini kuzatish va reja tekshiruvi kerak bo'lishi mumkin.",
        "timing_suggestions": [
            "Mushak og'rig'i, kuchsizlik yoki siydik rangi qorayishi bo'lsa shifokorga xabar bering.",
        ],
        "doctor_question": "Rosuvastatin bilan yangi dorilarim birga xavfsizmi va mushak belgilarini qanday kuzataman?",
    },
    "amlodipine": {
        "meal_timing": "consistent_time",
        "timing_message": "Amlodipine odatda kunning bir xil vaqtida qabul qilinadi; boshqa qon bosimi dorilari bilan bosh aylanishi yoki shish kuzatilishi mumkin.",
        "timing_suggestions": [
            "Bosh aylanishi, oyoq shishi yoki juda past bosim belgilarini kuzating.",
        ],
        "doctor_question": "Amlodipine boshqa qon bosimi dorilarim bilan jadvalda to'g'rimi?",
    },
    "bisoprolol": {
        "meal_timing": "consistent_time",
        "timing_message": "Bisoprolol/Concor odatda barqaror vaqtda qabul qilinadi; yurak urishi sekinlashishi, bosh aylanishi va diabetda qand belgilarini yashirishi mumkin.",
        "timing_suggestions": [
            "Puls juda sekinlashsa, bosh aylansa yoki holsizlik kuchaysa shifokorga xabar bering.",
        ],
        "doctor_question": "Bisoprolol uchun puls/qon bosimi va diabet monitoringi qanday bo'lishi kerak?",
    },
    "metoprolol": {
        "meal_timing": "consistent_time",
        "timing_message": "Metoprolol barqaror vaqtda ichilishi kerak; yurak urishi, bosh aylanishi va diabet konteksti bo'yicha monitoring muhim.",
        "timing_suggestions": [
            "Puls juda sekinlashsa, bosh aylansa yoki holsizlik kuchaysa shifokorga xabar bering.",
        ],
        "doctor_question": "Metoprolol uchun puls/qon bosimi va diabet monitoringi qanday bo'lishi kerak?",
    },
    "carvedilol": {
        "meal_timing": "verify_with_food",
        "timing_message": "Carvedilol ovqat bilan bog'liq tartibga ega bo'lishi mumkin; qon bosimi, puls va diabet konteksti bo'yicha monitoring kerak.",
        "timing_suggestions": [
            "Bosh aylanishi, past bosim yoki puls juda sekinlashishini kuzating.",
        ],
        "doctor_question": "Carvedilolni ovqat bilan qabul qilishim kerakmi va monitoring qanday bo'ladi?",
    },
    "ambroxol": {
        "meal_timing": "verify",
        "timing_message": "Ambroxol/Lazolvan balg'am ko'chirish uchun ishlatiladi; yo'tal sababi, kurs davomiyligi va boshqa sovuq-qotishma dorilar bilan dublikat tarkib tekshirilsin.",
        "timing_suggestions": [
            "Nafas qisilishi, yuqori isitma yoki qonli balg'am bo'lsa shifokorga murojaat qiling.",
        ],
        "doctor_question": "Ambroxolni qancha kun ichishim kerak va boshqa yo'tal dorilarim bilan dublikat emasmi?",
    },
    "pantoprazole": {
        "meal_timing": "before_meal_verify",
        "timing_message": "Pantoprazole/Nolpaza ko'pincha ovqatdan oldin qabul qilinadi; aniq vaqt va kurs davomiyligini retsept bo'yicha tasdiqlang.",
        "timing_suggestions": [
            "Uzoq muddat qabul qilayotgan bo'lsangiz, sabab va monitoringni shifokor bilan tekshiring.",
        ],
        "doctor_question": "Pantoprazole/Nolpaza'ni ovqatdan oldin qaysi vaqtda va qancha muddat ichishim kerak?",
    },
    "teraflu": {
        "meal_timing": "check_hidden_acetaminophen",
        "timing_message": "Teraflu turidagi shamollash dorilarida paratsetamol/acetaminophen bo'lishi mumkin; alohida paratsetamol bilan dublikat dozani tekshiring.",
        "timing_suggestions": [
            "Boshqa shamollash yoki og'riq qoldiruvchi dorilar tarkibida ham paratsetamol bor-yo'qligini tekshiring.",
            "Qon bosimi baland bo'lsa phenylephrine/decongestant tarkibini farmatsevt bilan tasdiqlang.",
        ],
        "doctor_question": "Teraflu tarkibidagi paratsetamol boshqa dorilarim bilan kunlik limitdan oshmayaptimi?",
    },
    "coldrex": {
        "meal_timing": "check_hidden_acetaminophen",
        "timing_message": "Coldrex turidagi shamollash dorilarida paratsetamol/acetaminophen bo'lishi mumkin; alohida paratsetamol bilan dublikat dozani tekshiring.",
        "timing_suggestions": [
            "Boshqa shamollash yoki og'riq qoldiruvchi dorilar tarkibida ham paratsetamol bor-yo'qligini tekshiring.",
            "Qon bosimi baland bo'lsa phenylephrine/decongestant tarkibini farmatsevt bilan tasdiqlang.",
        ],
        "doctor_question": "Coldrex tarkibidagi paratsetamol boshqa dorilarim bilan kunlik limitdan oshmayaptimi?",
    },
    "fervex": {
        "meal_timing": "check_hidden_acetaminophen",
        "timing_message": "Fervex turidagi shamollash dorilarida paratsetamol/acetaminophen bo'lishi mumkin; alohida paratsetamol bilan dublikat dozani tekshiring.",
        "timing_suggestions": [
            "Boshqa shamollash yoki og'riq qoldiruvchi dorilar tarkibida ham paratsetamol bor-yo'qligini tekshiring.",
            "Uyquchanlik beruvchi antihistamin tarkibi bo'lsa transport haydamang va alkohol bilan qo'shmang.",
        ],
        "doctor_question": "Fervex tarkibidagi paratsetamol boshqa dorilarim bilan kunlik limitdan oshmayaptimi?",
    },
    "antigrippin": {
        "meal_timing": "check_hidden_acetaminophen",
        "timing_message": "Antigrippin turidagi shamollash dorilarida paratsetamol/acetaminophen bo'lishi mumkin; dublikat dozani tekshiring.",
        "timing_suggestions": [
            "Boshqa shamollash yoki og'riq qoldiruvchi dorilar tarkibida ham paratsetamol bor-yo'qligini tekshiring.",
        ],
        "doctor_question": "Antigrippin tarkibidagi paratsetamol boshqa dorilarim bilan kunlik limitdan oshmayaptimi?",
    },
    "rinza": {
        "meal_timing": "check_hidden_acetaminophen",
        "timing_message": "Rinza turidagi shamollash dorilarida paratsetamol/acetaminophen va decongestant bo'lishi mumkin; dublikat doza va qon bosimi kontekstini tekshiring.",
        "timing_suggestions": [
            "Boshqa shamollash yoki og'riq qoldiruvchi dorilar tarkibida ham paratsetamol bor-yo'qligini tekshiring.",
            "Qon bosimi baland bo'lsa phenylephrine/decongestant tarkibini farmatsevt bilan tasdiqlang.",
        ],
        "doctor_question": "Rinza tarkibidagi paratsetamol va decongestant mening jadvalimga xavfsizmi?",
    },
    "citramon": {
        "meal_timing": "check_hidden_acetaminophen_aspirin",
        "timing_message": "Citramon tarkibida paratsetamol/acetaminophen va aspirin bo'lishi mumkin; alohida og'riq qoldiruvchi yoki qon suyultiruvchi dorilar bilan dublikat/riskni tekshiring.",
        "timing_suggestions": [
            "Paratsetamol va aspirin tarkibli boshqa dorilar bilan qo'shib ichmang.",
            "Oshqozon/qon ketish xavfi yoki warfarin/clopidogrel bo'lsa shifokor/farmatsevt bilan tasdiqlang.",
        ],
        "doctor_question": "Citramon tarkibidagi aspirin/paratsetamol boshqa dorilarim bilan xavfsizmi?",
    },
    "potassium chloride": {
        "meal_timing": "verify_potassium",
        "timing_message": "Potassium supplement ayrim qon bosimi/buyrak dorilari bilan qonda kaliy oshishi xavfini berishi mumkin.",
        "timing_suggestions": [
            "ACE/ARB, spironolactone yoki buyrak muammosi bo'lsa potassium qo'shimchasini shifokor/farmatsevt bilan tasdiqlang.",
        ],
        "doctor_question": "Potassium supplement uchun kaliy va buyrak monitoringi kerakmi?",
    },
    "spironolactone": {
        "meal_timing": "verify_potassium",
        "timing_message": "Spironolactone potassiumni ushlab qolishi mumkin; potassium supplement yoki ACE/ARB bilan monitoring kerak bo'lishi mumkin.",
        "timing_suggestions": [
            "Kaliy qo'shimchasi, ACE/ARB yoki buyrak muammosi bo'lsa qonda kaliy tekshiruvini so'rang.",
        ],
        "doctor_question": "Spironolactone bilan kaliy/ACE/ARB kombinatsiyasida monitoring qanday bo'ladi?",
    },
}

DOSE_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*(mg|mcg|mkg|g|ml|iu|unit|units|tabletka|tablet|tabl|tab|dona|kapsula|capsule)?", re.IGNORECASE)


def get_drug_knowledge(
    name: str,
    dosage: str | None = None,
    *,
    language: str = "uz",
    include_label: bool = True,
    doses_per_day: int | None = None,
) -> dict:
    """Resolve a patient-entered drug name and produce a safe patient-facing knowledge card."""
    clean_name = _clean_name(name)
    search_name = _canonical_search_name(clean_name)
    rxnorm = _resolve_rxnorm(search_name)
    ingredients = _resolve_ingredients(rxnorm["rxcui"]) if rxnorm["rxcui"] else _profile_ingredients(rxnorm)
    dose_review = _review_dosage(dosage or "")
    daily_dose_review = _review_daily_dose(rxnorm["name"], dose_review, doses_per_day)
    administration_review = _administration_review(rxnorm["name"])
    label_evidence = (
        _resolve_label_evidence(tuple(_label_search_terms(search_name, rxnorm, ingredients)))
        if include_label
        else _empty_label_evidence()
    )
    warnings = []
    if not rxnorm["rxcui"]:
        warnings.append("Dori nomi xalqaro bazada aniq topilmadi. Quti yoki retseptdagi nomni qayta tekshiring.")
    if dose_review["needs_review"]:
        warnings.append(dose_review["message"])
    if daily_dose_review["level"] in {"review", "caution"}:
        warnings.append(daily_dose_review["message"])
    if label_evidence["has_boxed_warning"]:
        warnings.append("FDA labelda boxed warning bor. Bu dorini albatta shifokor/farmatsevt bilan tasdiqlang.")

    return {
        "query": name,
        "normalized_query": search_name,
        "rxcui": rxnorm["rxcui"],
        "rxnorm_name": rxnorm["name"],
        "term_type": rxnorm["term_type"],
        "ingredients": ingredients,
        "dose_review": dose_review,
        "daily_dose_review": daily_dose_review,
        "administration_review": administration_review,
        "label_evidence": label_evidence,
        "official_sources": _official_sources(search_name, rxnorm, label_evidence),
        "patient_summary": _patient_summary(name, rxnorm, ingredients, language),
        "warnings": warnings,
        "questions_for_doctor": _doctor_questions(name, rxnorm, ingredients, dose_review, daily_dose_review, administration_review, label_evidence),
        "source": "RxNorm API + openFDA label API + local aliases" if rxnorm["rxcui"] else "Local fallback",
        "disclaimer": "Bu ma'lumot shifokor yoki farmatsevt maslahatining o'rnini bosmaydi.",
    }


def search_drugs(query: str, *, limit: int = 8) -> dict:
    """Search official/local medication names for patient-entered text."""
    clean_query = _clean_name(query)
    if not clean_query:
        return {"query": query, "normalized_query": clean_query, "results": []}

    results: list[dict] = []
    seen: set[str] = set()

    def add_result(rxnorm: dict, source: str, score: int | None = None, matched_text: str | None = None) -> None:
        key = str(rxnorm.get("rxcui") or rxnorm.get("name") or matched_text or "").lower()
        if not key or key in seen:
            return
        seen.add(key)
        ingredients = _resolve_ingredients(rxnorm.get("rxcui")) if rxnorm.get("rxcui") else _profile_ingredients(rxnorm)
        results.append(
            {
                "name": rxnorm.get("name") or matched_text,
                "rxcui": rxnorm.get("rxcui"),
                "term_type": rxnorm.get("term_type"),
                "ingredients": ingredients,
                "score": score,
                "source": source,
                "matched_text": matched_text,
                "official_sources": _official_sources(clean_query, rxnorm, _empty_label_evidence()),
            }
        )

    for alias, canonical in LOCAL_NAME_ALIASES.items():
        if clean_query in alias or clean_query in canonical:
            add_result(_resolve_rxnorm(canonical), "Local alias + RxNorm", 100, alias)
            if len(results) >= limit:
                break

    if len(results) < limit:
        for match in _local_name_matches(clean_query, limit=max(limit * 2, 8), canonical_threshold=False):
            add_result(
                _resolve_rxnorm(match["canonical"]),
                "Local fuzzy + RxNorm",
                match["score"],
                match["matched_text"],
            )
            if len(results) >= limit:
                break

    best_local_score = max((int(item["score"] or 0) for item in results if str(item["source"]).startswith("Local")), default=0)
    if best_local_score < 90:
        rxnav_term = _canonical_search_name(clean_query) or _latinize_cyrillic(clean_query)
        for candidate in _rxnav_approximate_candidates(rxnav_term, limit=max(limit * 2, 8)):
            rxcui = str(candidate.get("rxcui") or "").strip()
            if not rxcui:
                continue
            props = _rxnav_properties(rxcui)
            if props.get("rxcui"):
                add_result(
                    {
                        "rxcui": props.get("rxcui"),
                        "name": props.get("name"),
                        "term_type": props.get("tty"),
                    },
                    "RxNav approximateTerm",
                    _safe_int(candidate.get("score")),
                    rxnav_term,
                )
            if len(results) >= limit:
                break

    return {"query": query, "normalized_query": clean_query, "results": results[:limit]}


def _clean_name(value: str) -> str:
    return " ".join(re.sub(r"[^a-zA-Zа-яА-ЯёЁ0-9' ]+", " ", value.lower()).split())


def _canonical_search_name(clean_name: str) -> str:
    exact = LOCAL_NAME_ALIASES.get(clean_name)
    if exact:
        return exact
    matches = _local_name_matches(clean_name, limit=1, canonical_threshold=True)
    return matches[0]["canonical"] if matches else clean_name


@lru_cache(maxsize=1)
def _local_search_entries() -> tuple[dict, ...]:
    entries: list[dict] = []
    seen: set[tuple[str, str]] = set()

    def add(alias: str, canonical: str) -> None:
        clean_alias = _clean_name(alias)
        if not clean_alias:
            return
        key = (_match_key(clean_alias), canonical)
        if key in seen:
            return
        seen.add(key)
        entries.append(
            {
                "alias": clean_alias,
                "canonical": canonical,
                "match_keys": tuple(sorted(_match_keys(clean_alias))),
            }
        )

    for alias, canonical in LOCAL_NAME_ALIASES.items():
        add(alias, canonical)
    for canonical, profile in LOCAL_DRUG_PROFILES.items():
        add(canonical, canonical)
        add(str(profile.get("name") or ""), canonical)
    return tuple(entries)


def _local_name_matches(clean_query: str, *, limit: int = 8, canonical_threshold: bool = False) -> list[dict]:
    if not clean_query:
        return []

    query_key = _match_key(clean_query)
    threshold = _fuzzy_threshold(query_key, canonical_threshold=canonical_threshold)
    best_by_canonical: dict[str, dict] = {}

    for entry in _local_search_entries():
        score = _best_match_score(clean_query, entry["match_keys"])
        if score < threshold:
            continue
        canonical = str(entry["canonical"])
        current = best_by_canonical.get(canonical)
        if current is None or score > current["score"]:
            best_by_canonical[canonical] = {
                "canonical": canonical,
                "matched_text": entry["alias"],
                "score": int(round(score)),
            }

    return sorted(best_by_canonical.values(), key=lambda item: (-item["score"], item["canonical"]))[:limit]


def _best_match_score(query: str, candidate_keys: tuple[str, ...]) -> float:
    query_keys = _match_keys(query)
    best = 0.0
    for query_key in query_keys:
        if not query_key:
            continue
        for candidate_key in candidate_keys:
            if not candidate_key:
                continue
            if query_key == candidate_key:
                best = max(best, 100.0)
                continue
            if len(query_key) >= 3 and (query_key in candidate_key or candidate_key in query_key):
                best = max(best, 93.0 if query_key in candidate_key else 88.0)
            ratio = SequenceMatcher(None, query_key, candidate_key).ratio() * 100
            best = max(best, ratio)
            distance = _bounded_edit_distance(query_key, candidate_key, max_distance=4)
            if distance is not None:
                penalty = 7 if max(len(query_key), len(candidate_key)) >= 9 else 10
                best = max(best, 100 - (distance * penalty))
    return best


def _fuzzy_threshold(match_key: str, *, canonical_threshold: bool) -> int:
    length = len(match_key.replace(" ", ""))
    if length <= 3:
        base = 96
    elif length <= 5:
        base = 88
    elif length <= 8:
        base = 84
    else:
        base = 84
    return max(base + 4, 84) if canonical_threshold else base


def _match_keys(value: str) -> set[str]:
    base = _match_key(value)
    variants = {
        base,
        base.replace("ts", "c"),
        base.replace("c", "ts"),
        base.replace("kh", "h").replace("x", "h"),
        base.replace("ks", "x"),
        base.replace("iy", "i"),
        base.replace("ph", "f"),
    }
    return {item for item in variants if item}


def _match_key(value: str) -> str:
    latin = _latinize_cyrillic(_clean_name(value))
    latin = latin.replace("'", "")
    latin = latin.replace("ʼ", "")
    latin = latin.replace("`", "")
    latin = latin.replace("’", "")
    latin = latin.replace("shch", "sch")
    latin = latin.replace("yo", "io")
    latin = latin.replace("yu", "iu")
    latin = latin.replace("ya", "ia")
    return latin


def _latinize_cyrillic(value: str) -> str:
    table = {
        "а": "a",
        "б": "b",
        "в": "v",
        "г": "g",
        "д": "d",
        "е": "e",
        "ё": "e",
        "ж": "zh",
        "з": "z",
        "и": "i",
        "й": "y",
        "к": "k",
        "л": "l",
        "м": "m",
        "н": "n",
        "о": "o",
        "п": "p",
        "р": "r",
        "с": "s",
        "т": "t",
        "у": "u",
        "ф": "f",
        "х": "kh",
        "ц": "ts",
        "ч": "ch",
        "ш": "sh",
        "щ": "shch",
        "ъ": "",
        "ы": "y",
        "ь": "",
        "э": "e",
        "ю": "yu",
        "я": "ya",
    }
    return "".join(table.get(char, char) for char in value.lower())


def _bounded_edit_distance(left: str, right: str, *, max_distance: int) -> int | None:
    if abs(len(left) - len(right)) > max_distance:
        return None
    previous = list(range(len(right) + 1))
    for i, left_char in enumerate(left, 1):
        current = [i]
        row_min = i
        for j, right_char in enumerate(right, 1):
            insert_cost = current[j - 1] + 1
            delete_cost = previous[j] + 1
            replace_cost = previous[j - 1] + (left_char != right_char)
            value = min(insert_cost, delete_cost, replace_cost)
            current.append(value)
            row_min = min(row_min, value)
        if row_min > max_distance:
            return None
        previous = current
    distance = previous[-1]
    return distance if distance <= max_distance else None


@lru_cache(maxsize=512)
def _resolve_rxnorm(name: str) -> dict:
    if not name:
        return {"rxcui": None, "name": None, "term_type": None}
    if name in LOCAL_DRUG_PROFILES:
        return LOCAL_DRUG_PROFILES[name]
    rxcui = _find_rxcui(name)
    if not rxcui:
        return {"rxcui": None, "name": None, "term_type": None}
    props = _rxnav_json(f"/rxcui/{urllib.parse.quote(rxcui)}/properties.json").get("properties", {})
    return {
        "rxcui": props.get("rxcui") or rxcui,
        "name": props.get("name"),
        "term_type": props.get("tty"),
    }


def _find_rxcui(name: str) -> str | None:
    for search_mode in ("2", "1", "0"):
        payload = _rxnav_json("/rxcui.json", {"name": name, "search": search_mode})
        ids = payload.get("idGroup", {}).get("rxnormId") or []
        if ids:
            return str(ids[0])
    return None


@lru_cache(maxsize=512)
def _rxnav_properties(rxcui: str) -> dict:
    return _rxnav_json(f"/rxcui/{urllib.parse.quote(rxcui)}/properties.json").get("properties", {})


@lru_cache(maxsize=512)
def _rxnav_approximate_candidates(term: str, limit: int = 8) -> list[dict]:
    payload = _rxnav_json("/approximateTerm.json", {"term": term, "maxEntries": str(limit)})
    return payload.get("approximateGroup", {}).get("candidate") or []


def _safe_int(value: object) -> int | None:
    try:
        return int(str(value))
    except (TypeError, ValueError):
        return None


@lru_cache(maxsize=512)
def _resolve_ingredients(rxcui: str | None) -> list[dict]:
    if not rxcui:
        return []
    for profile in LOCAL_DRUG_PROFILES.values():
        if profile["rxcui"] == rxcui:
            return _profile_ingredients(profile) or [{"rxcui": profile["rxcui"], "name": profile["name"]}]
    payload = _rxnav_json(f"/rxcui/{urllib.parse.quote(rxcui)}/related.json", {"tty": "IN"})
    groups = payload.get("relatedGroup", {}).get("conceptGroup") or []
    ingredients: list[dict] = []
    for group in groups:
        for item in group.get("conceptProperties") or []:
            ingredients.append(
                {
                    "rxcui": item.get("rxcui"),
                    "name": item.get("name"),
                }
            )
    return ingredients[:6]


def _profile_ingredients(profile: dict) -> list[dict]:
    explicit = profile.get("ingredients")
    if isinstance(explicit, list):
        result = []
        for item in explicit:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()
            if not name:
                continue
            result.append({"rxcui": item.get("rxcui"), "name": name})
        return result[:8]
    return []


def _rxnav_json(path: str, params: dict | None = None) -> dict:
    query = f"?{urllib.parse.urlencode(params)}" if params else ""
    url = f"{RXNAV_BASE_URL}{path}{query}"
    try:
        with urllib.request.urlopen(url, timeout=TIMEOUT_SECONDS) as response:
            return json.loads(response.read().decode("utf-8"))
    except Exception as exc:
        logger.info("RxNav request failed for %s: %s", url, exc)
        return {}


def _label_search_terms(search_name: str, rxnorm: dict, ingredients: list[dict]) -> list[str]:
    terms = [str(rxnorm.get("name") or "")]
    terms.extend(str(item.get("name") or "") for item in ingredients)
    terms.append(search_name)
    return list(dict.fromkeys(term.strip().lower() for term in terms if term and term.strip()))


def _empty_label_evidence() -> dict:
    return {
        "found": False,
        "found_by": None,
        "set_id": None,
        "effective_time": None,
        "has_boxed_warning": False,
        "has_active_ingredient": False,
        "has_dosage_and_administration": False,
        "has_contraindications": False,
        "has_drug_interactions": False,
        "has_warnings": False,
        "snippets": [],
        "source": "openFDA Drug Label API",
    }


def _official_sources(search_name: str, rxnorm: dict, label_evidence: dict) -> list[dict]:
    sources = []
    if rxnorm.get("rxcui"):
        sources.append(
            {
                "name": "RxNorm / RxNav",
                "type": "drug_normalization",
                "status": "found",
                "url": f"{RXNAV_BASE_URL}/rxcui/{urllib.parse.quote(str(rxnorm['rxcui']))}/properties.json",
            }
        )
    else:
        sources.append(
            {
                "name": "RxNorm / RxNav",
                "type": "drug_normalization",
                "status": "not_found",
                "url": f"{RXNAV_BASE_URL}/rxcui.json?{urllib.parse.urlencode({'name': search_name})}",
            }
        )
    if label_evidence.get("found"):
        set_id = label_evidence.get("set_id")
        sources.append(
            {
                "name": "openFDA / DailyMed label",
                "type": "official_label",
                "status": "found",
                "url": f"https://dailymed.nlm.nih.gov/dailymed/drugInfo.cfm?setid={set_id}" if set_id else OPENFDA_LABEL_URL,
            }
        )
    else:
        sources.append(
            {
                "name": "openFDA / DailyMed label",
                "type": "official_label",
                "status": "not_found",
                "url": OPENFDA_LABEL_URL,
            }
        )
    return sources


@lru_cache(maxsize=512)
def _resolve_label_evidence(terms: tuple[str, ...]) -> dict:
    for term in terms:
        for field in ("openfda.generic_name", "openfda.substance_name", "openfda.brand_name"):
            payload = _openfda_label_json(field, term)
            results = payload.get("results") or []
            if results:
                return _label_payload(results[0], term, field)
    return _empty_label_evidence()


def _openfda_label_json(field: str, term: str) -> dict:
    params = {"search": f'{field}:"{term}"', "limit": "1"}
    url = f"{OPENFDA_LABEL_URL}?{urllib.parse.urlencode(params)}"
    try:
        with urllib.request.urlopen(url, timeout=TIMEOUT_SECONDS) as response:
            return json.loads(response.read().decode("utf-8"))
    except Exception as exc:
        logger.info("openFDA label request failed for %s=%s: %s", field, term, exc)
        return {}


def _label_payload(result: dict, term: str, field: str) -> dict:
    snippets = []
    for key, label in (
        ("active_ingredient", "Active ingredient"),
        ("dosage_and_administration", "Dosage and administration"),
        ("drug_interactions", "Drug interactions"),
        ("contraindications", "Contraindications"),
        ("warnings", "Warnings"),
        ("boxed_warning", "Boxed warning"),
    ):
        values = result.get(key) or []
        if values:
            snippets.append(
                {
                    "section": label,
                    "text": _compact_label_text(str(values[0])),
                }
            )
    return {
        "found": True,
        "found_by": {"field": field, "term": term},
        "set_id": result.get("set_id"),
        "effective_time": result.get("effective_time"),
        "has_boxed_warning": bool(result.get("boxed_warning")),
        "has_active_ingredient": bool(result.get("active_ingredient")),
        "has_dosage_and_administration": bool(result.get("dosage_and_administration")),
        "has_contraindications": bool(result.get("contraindications")),
        "has_drug_interactions": bool(result.get("drug_interactions")),
        "has_warnings": bool(result.get("warnings")),
        "snippets": snippets[:4],
        "source": "openFDA Drug Label API (FDA Structured Product Labeling)",
    }


def _compact_label_text(text: str, max_chars: int = 320) -> str:
    compact = " ".join(text.replace("\n", " ").split())
    return compact if len(compact) <= max_chars else f"{compact[: max_chars - 1].rstrip()}…"


def _review_dosage(raw: str) -> dict:
    value = raw.strip()
    matches = DOSE_RE.findall(value)
    numbers = [number.replace(",", ".") for number, _unit in matches]
    units = [unit.lower() for _number, unit in matches if unit]
    dose_parts = _dose_parts(matches)
    estimated_mg = _estimated_single_dose_mg(dose_parts, value)
    if not value:
        return {
            "raw": raw,
            "amounts": [],
            "units": [],
            "estimated_single_dose_amount_mg": None,
            "dose_count": None,
            "needs_review": True,
            "message": "Doza kiritilmagan. Retseptdagi doza va birlikni yozing.",
        }
    if not matches or not units:
        return {
            "raw": raw,
            "amounts": numbers,
            "units": units,
            "estimated_single_dose_amount_mg": estimated_mg,
            "dose_count": _dose_count(dose_parts, value),
            "needs_review": True,
            "message": "Dozada birlik aniq emas. Masalan: 500mg, 5ml yoki 1 tabletka deb yozing.",
        }
    if len(numbers) >= 2:
        if estimated_mg is not None:
            count = _dose_count(dose_parts, value)
            strength_mg = estimated_mg / count if count else estimated_mg
            count_text = f"{count:g} dona x {strength_mg:g}mg strength" if count else f"{estimated_mg:g}mg"
            return {
                "raw": raw,
                "amounts": numbers,
                "units": units,
                "estimated_single_dose_amount_mg": estimated_mg,
                "dose_count": count,
                "needs_review": True,
                "message": f"Dozada bir nechta raqam bor, lekin {count_text} asosida taxminiy single-dose {estimated_mg:g}mg deb hisoblandi. Retsept bilan tasdiqlang.",
            }
        return {
            "raw": raw,
            "amounts": numbers,
            "units": units,
            "estimated_single_dose_amount_mg": None,
            "dose_count": _dose_count(dose_parts, value),
            "needs_review": True,
            "message": "Dozada bir nechta raqam bor. Bu kuchi, miqdori yoki kunlik sonimi — shifokor bilan aniqlashtiring.",
        }
    return {
        "raw": raw,
        "amounts": numbers,
        "units": units,
        "estimated_single_dose_amount_mg": estimated_mg,
        "dose_count": _dose_count(dose_parts, value),
        "needs_review": False,
        "message": "Doza formati tushunarli ko'rinyapti, lekin retsept bilan mosligini tasdiqlang.",
    }


def _review_daily_dose(rxnorm_name: str | None, dose_review: dict, doses_per_day: int | None) -> dict:
    base = {
        "doses_per_day": doses_per_day,
        "estimated_daily_amount_mg": None,
        "level": "unknown",
        "message": "Kunlik umumiy doza hisoblanmadi.",
        "source": "Local MVP daily-dose sanity thresholds; verify clinically",
    }
    if not doses_per_day:
        return {
            **base,
            "message": "Kunlik umumiy doza hisoblanmadi, chunki qabul soni noma'lum.",
        }
    amount_mg = _single_dose_amount_mg(dose_review)
    if amount_mg is None:
        return {
            **base,
            "message": "Kunlik umumiy doza hisoblanmadi, chunki doza mg formatida aniq emas.",
        }
    daily_amount = round(amount_mg * doses_per_day, 2)
    name = str(rxnorm_name or "").lower().strip()
    rule = LOCAL_DAILY_DOSE_RULES.get(name)
    if not rule:
        return {
            **base,
            "estimated_daily_amount_mg": daily_amount,
            "level": "unknown",
            "message": f"Taxminiy kunlik miqdor: {daily_amount:g}mg/kun. Bu dori uchun lokal threshold qo'shilmagan, retsept bilan tasdiqlang.",
        }
    if daily_amount > rule["caution_at_mg"]:
        return {
            **base,
            "estimated_daily_amount_mg": daily_amount,
            "level": "caution",
            "message": rule["caution_message"],
        }
    if daily_amount > rule["review_at_mg"]:
        return {
            **base,
            "estimated_daily_amount_mg": daily_amount,
            "level": "review",
            "message": rule["review_message"],
        }
    return {
        **base,
        "estimated_daily_amount_mg": daily_amount,
        "level": "ok",
        "message": f"Taxminiy kunlik miqdor: {daily_amount:g}mg/kun. Lokal sanity threshold bo'yicha katta signal ko'rinmadi.",
    }


def _administration_review(rxnorm_name: str | None) -> dict:
    name = str(rxnorm_name or "").lower().strip()
    rule = LOCAL_ADMINISTRATION_RULES.get(name)
    if not rule:
        return {
            "found": False,
            "meal_timing": "verify",
            "timing_message": "Bu dori uchun lokal ovqat/vaqt qoidasi qo'shilmagan. Retsept yoki label bo'yicha tasdiqlang.",
            "timing_suggestions": [],
            "questions_for_doctor": ["Bu dorini ovqat bilanmi yoki ovqatsiz ichishim kerak?"],
            "source": "Local MVP administration rules; verify with label/clinician",
        }
    return {
        "found": True,
        "meal_timing": rule["meal_timing"],
        "timing_message": rule["timing_message"],
        "timing_suggestions": rule["timing_suggestions"],
        "questions_for_doctor": [rule["doctor_question"]],
        "source": "DailyMed/MedlinePlus-derived local administration rule; verify clinically",
    }


def _single_dose_amount_mg(dose_review: dict) -> float | None:
    estimated = dose_review.get("estimated_single_dose_amount_mg")
    if estimated is not None:
        try:
            return float(estimated)
        except (TypeError, ValueError):
            pass
    amounts = dose_review.get("amounts") or []
    units = dose_review.get("units") or []
    if len(amounts) != 1 or len(units) != 1:
        return None
    try:
        amount = float(str(amounts[0]).replace(",", "."))
    except ValueError:
        return None
    unit = str(units[0]).lower()
    if unit == "mg":
        return amount
    if unit == "g":
        return amount * 1000
    if unit in {"mcg", "mkg"}:
        return amount / 1000
    return None


def _dose_parts(matches: list[tuple[str, str]]) -> list[dict]:
    parts = []
    for number, unit in matches:
        try:
            amount = float(str(number).replace(",", "."))
        except ValueError:
            continue
        parts.append({"amount": amount, "unit": str(unit or "").lower()})
    return parts


def _estimated_single_dose_mg(parts: list[dict], raw: str) -> float | None:
    strengths = [
        _amount_to_mg(part["amount"], part["unit"])
        for part in parts
        if part.get("unit") in {"mg", "g", "mcg", "mkg"}
    ]
    strengths = [item for item in strengths if item is not None]
    if len(strengths) != 1:
        return None
    count = _dose_count(parts, raw) or 1
    return round(float(strengths[0]) * count, 4)


def _dose_count(parts: list[dict], raw: str) -> float | None:
    count_units = {"tabletka", "tablet", "tabl", "tab", "dona", "kapsula", "capsule"}
    for part in parts:
        if part.get("unit") in count_units:
            return float(part["amount"])

    raw_lower = raw.lower()
    if any(marker in raw_lower for marker in ("x", "×", "*")):
        no_unit_numbers = [float(part["amount"]) for part in parts if not part.get("unit")]
        if len(no_unit_numbers) == 1 and 0 < no_unit_numbers[0] <= 12:
            return no_unit_numbers[0]
    return None


def _amount_to_mg(amount: float, unit: str) -> float | None:
    if unit == "mg":
        return amount
    if unit == "g":
        return amount * 1000
    if unit in {"mcg", "mkg"}:
        return amount / 1000
    return None


def _patient_summary(query: str, rxnorm: dict, ingredients: list[dict], language: str) -> str:
    if not rxnorm["rxcui"]:
        ingredient_names = ", ".join(item["name"] for item in ingredients if item.get("name"))
        if ingredient_names:
            return (
                f"{query} lokal dori lug'atida {rxnorm.get('name') or 'kombinatsion dori'} sifatida topildi. "
                f"Tarkibida bo'lishi mumkin: {ingredient_names}. Qutidagi tarkib bilan tasdiqlang."
            )
        return f"{query} nomi xalqaro RxNorm bazasida aniq topilmadi. Qutidagi nomni rasmga olib yoki shifokorga ko'rsatib tasdiqlang."
    ingredient_names = ", ".join(item["name"] for item in ingredients if item.get("name"))
    if ingredient_names and ingredient_names.lower() != str(rxnorm["name"] or "").lower():
        return f"{query} RxNorm bo'yicha {rxnorm['name']} sifatida topildi. Faol modda: {ingredient_names}."
    return f"{query} RxNorm bo'yicha {rxnorm['name']} sifatida topildi. Endi jadval va doza shifokor ko'rsatmasi bilan mos bo'lishi kerak."


def _doctor_questions(
    name: str,
    rxnorm: dict,
    ingredients: list[dict],
    dose_review: dict,
    daily_dose_review: dict,
    administration_review: dict,
    label_evidence: dict,
) -> list[str]:
    questions = []
    if rxnorm["rxcui"]:
        questions.append(f"{name} ({rxnorm['name']}) mening hozirgi dorilarim bilan birga xavfsizmi?")
    else:
        questions.append(f"{name} nomi to'g'ri yozilganmi va qaysi faol modda ekanini tasdiqlaysizmi?")
    if ingredients:
        questions.append(f"Faol modda ({', '.join(item['name'] for item in ingredients if item.get('name'))}) dublikat bo'lib qolmayaptimi?")
    if dose_review["needs_review"]:
        questions.append("Doza yozilishi va kunlik qabul soni retseptga to'g'rimi?")
    if daily_dose_review.get("level") in {"review", "caution"}:
        questions.append("Taxminiy kunlik doza mening yoshim/holatim uchun xavfsizmi?")
    questions.extend(administration_review.get("questions_for_doctor") or [])
    if label_evidence.get("has_drug_interactions"):
        questions.append("FDA labeldagi Drug Interactions bo'limi mening hozirgi dorilarimga tegishlimi?")
    if label_evidence.get("has_contraindications"):
        questions.append("FDA labeldagi Contraindications bo'limida menga tegishli holat bormi?")
    questions.append("Bu dorini ovqat bilanmi yoki ovqatsiz ichishim kerak?")
    return questions[:5]
