# Extended UM Synthetic Data Generator

## ✅ Complete - 9 Files Generated

### Quick Start
```bash
python generate_um_synthetic_data_extended.py
```

**Output:** 9 files created in ~5 seconds

---

## What Was Generated

### Original 4 Files (125 IP + 200 OP cases)
1. **SYNTHETIC_Inpatient_Services_Q1_2024.xlsx** (125 cases)
2. **SYNTHETIC_Inpatient_Avoided_Days_Q1_2024.xlsx** (17 denied cases)
3. **SYNTHETIC_Outpatient_Services_Q1_2024.xlsx** (200 cases)
4. **SYNTHETIC_Enrollment_Q1_2024.xlsx** (3 months)

### NEW 5 Files (Extended Datasets)

#### 5. SYNTHETIC_Rate_Tables.csv
**Purpose:** Dollar amounts for savings calculations

**Contents:**
- 8 inpatient rates (Acute Medical: $3,878/day, Skilled: $1,050/day, etc.)
- 6 outpatient rates (IOP Psych: $374/unit, PHP Substance Abuse: $1,259/unit, etc.)
- Effective dates
- 14 total rates

**Use:** Apply to denied days/units to calculate savings

---

#### 6. SYNTHETIC_ICD10_Chapter_Mapping.csv
**Purpose:** Map diagnosis codes to ICD-10 chapters for reporting

**Contents:**
- 18 diagnosis codes (all codes used in inpatient data)
- ICD-10 chapter numbers (5, 6, 9, 10, 11, 13, 15, 18, 19)
- Chapter titles ("Diseases of the circulatory system", etc.)
- Category ranges (I00-I99, J00-J99, etc.)

**Use:** Group cases by diagnosis category for Step 3D DRG report

**Example:**
```csv
ICD10_Code,Description,Chapter_Number,Chapter_Title,Category
I21.9,Acute myocardial infarction,9,Diseases of the circulatory system,I00-I99
J44.1,COPD with acute exacerbation,10,Diseases of the respiratory system,J00-J99
```

---

#### 7. SYNTHETIC_UM_Fees_Q1_2024.xlsx
**Purpose:** Calculate net savings and ROI

**Contents:**
- Inpatient reviews: 125 × $125 = $15,625
- Outpatient reviews: 200 × $75 = $15,000
- **Total UM Fees: $30,625**

**Use:** 
```
Gross Savings = Inpatient Savings + Outpatient Savings
Net Savings = Gross Savings - UM Fees
ROI = Gross Savings / UM Fees
```

**Example:**
```
If Gross Savings = $400,000
Then Net Savings = $400,000 - $30,625 = $369,375
And ROI = $400,000 / $30,625 = 13.06:1
```

---

#### 8. SYNTHETIC_Readmissions_Q1_2024.xlsx
**Purpose:** Track 30-day readmission rates

**Contents:**
- 7 readmissions (12% of completed cases)
- 1 readmission within 30 days (14% of readmissions)
- Links to original case IDs
- Diagnosis-related flag
- Potentially preventable flag

**Columns:**
- Original_Case_ID, Readmit_Case_ID
- Member_ID, Member_Name
- Original_Admit_Date, Original_Discharge_Date
- Readmit_Date, Days_Between
- Within_30_Days (Yes/No)
- Diagnosis_Related (Yes/No)
- Potentially_Preventable (Yes/No)

**Use:** Calculate 30-day readmission rate for executive summary

---

#### 9. SYNTHETIC_Case_Management_Status_Q1_2024.xlsx
**Purpose:** Track care management engagement

**Contents:**
- 31 members (25% of inpatient cases)
- Status breakdown:
  - Engaged: ~70%
  - Rejected by Member: ~20%
  - Pending: ~10%
- Case managers (pool of 5 names reused)
- Program types (Disease Management, Discharge Planning, etc.)

**Columns:**
- Case_ID, Member_ID, Member_Name
- Date_Identified, Engaged_Date, Case_Closed_Date
- Days_Open, Case_Status
- Program_Type, Case_Manager_Name
- Intervention_Type, Outcome

**Use:** Report CM referrals, enrollments, and outcomes for executive summary

---

## Key Features

### Deterministic Output
Same seed (42) produces identical data every run:
```python
Faker.seed(42)
random.seed(42)
```

### Synthetic Markers
All files include:
- `DATA_SOURCE = 'SYNTHETIC - FOR TESTING ONLY'`
- `Member_ID` prefix: `SYN`
- `GENERATED_DATE`: Timestamp of generation

### Data Relationships
- **Rate Tables** → Link to Inpatient/Outpatient by Review_Type
- **ICD-10 Mapping** → Link to Inpatient by Primary_Diagnosis_Code
- **UM Fees** → Calculated from Inpatient + Outpatient counts
- **Readmissions** → Link to Inpatient by Original_Case_ID
- **Case Management** → Link to Inpatient by Case_ID

---

## Testing the AI Harness

### Known Answers for Validation

**UM Statistics:**
- Total inpatient: 125 cases
- Total outpatient: 200 cases
- Denied cases: 17 (13.6%)

**Rates (from Rate Tables CSV):**
- Acute Medical: $3,878/day
- Skilled: $1,050/day
- PHP Substance Abuse: $1,259/unit

**UM Fees:**
- Total: $30,625.00
- Breakdown: $15,625 (IP) + $15,000 (OP)

**Readmissions:**
- Total: 7 readmissions
- Within 30 days: 1 (14.3% of readmissions)
- 30-day readmission rate: 1 / 102 completed cases = 0.98%

**Case Management:**
- Total referrals: 31 members
- Engaged: ~22 members (70%)
- Rejected: ~6 members (20%)

---

## Sample Calculations

### Inpatient Savings (Example)
```
Denied Case: Acute Medical, 3 denied days
Rate from Rate Tables CSV: $3,878/day
Savings = 3 × $3,878 = $11,634
```

### ROI Calculation
```
Given:
- Inpatient Savings: $158,508 (from avoided days)
- Outpatient Savings: $238,781 (from denied units)
- Gross Savings: $397,289
- UM Fees: $30,625 (from UM Fees file)

Calculate:
- Net Savings: $397,289 - $30,625 = $366,664
- ROI: $397,289 / $30,625 = 12.97:1
```

### 30-Day Readmission Rate
```
Given:
- Total completed inpatient cases: 102 (excludes denied/cancelled)
- 30-day readmissions: 1

Calculate:
- 30-day readmission rate: (1 / 102) × 100 = 0.98%
```

---

## File Sizes

| File | Size | Rows |
|------|------|------|
| Inpatient Services | 17 KB | 125 |
| Avoided Days | 5.9 KB | 17 |
| Outpatient Services | 20 KB | 200 |
| Enrollment | 5.0 KB | 3 |
| **Rate Tables** | **1.6 KB** | **14** |
| **ICD-10 Mapping** | **3.0 KB** | **18** |
| **UM Fees** | **5.0 KB** | **2** |
| **Readmissions** | **5.7 KB** | **7** |
| **Case Management** | **7.8 KB** | **31** |

---

## Next Steps for Nicholas

1. **Update your AI harness** to load all 9 files
2. **Use Rate Tables CSV** for savings calculations (don't hardcode rates)
3. **Test ICD-10 grouping** using the mapping CSV
4. **Validate ROI** using the UM Fees file ($30,625 total)
5. **Calculate readmission rate** using the readmissions file
6. **Report CM metrics** using the case management file

---

## Dependencies

```bash
pip install pandas faker openpyxl
```

---

## Questions?

Contact: Elvis Kimara, Telligen Data Engineering

**Generated:** October 21, 2026  
**Version:** Extended v1.0 (9 files)
