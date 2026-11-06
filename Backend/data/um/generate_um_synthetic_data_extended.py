"""
Extended UM Synthetic Data Generator
Run: python generate_um_synthetic_data_extended.py
Output: 9 Excel/CSV files in current directory
"""

import pandas as pd
import random
from datetime import datetime, timedelta
from faker import Faker

fake = Faker()
Faker.seed(42)
random.seed(42)

def generate_name():
    return f"{fake.last_name()}, {fake.first_name()}"

def map_service_type(review_type):
    mapping = {
        'Acute Medical': 'Medical', 'Acute Surgical': 'Surgical',
        'Acute Maternity': 'Maternity', 'Acute Rehab': 'Rehabilitation',
        'LTAC': 'Long Term Acute', 'Skilled': 'Skilled Nursing',
        'Residential Substance Abuse': 'Substance Abuse',
        'Residential Psychiatric': 'Psychiatric'
    }
    return mapping.get(review_type, 'Other')

def generate_facility_name(review_type):
    cities = ['Springfield', 'Riverside', 'Lakeside', 'Hillside', 'Valley']
    types = {
        'Acute Medical': ['Regional Medical Center', 'Community Hospital'],
        'Acute Surgical': ['Surgical Center', 'Medical Center'],
        'Skilled': ['Skilled Nursing Facility', 'Care Center']
    }
    return f"{random.choice(cities)} {random.choice(types.get(review_type, ['Medical Center']))}"

def select_diagnosis_code(review_type):
    codes = {
        'Acute Medical': ['I21.9', 'I50.9', 'J44.1', 'J18.9'],
        'Acute Surgical': ['S72.001A', 'K40.90', 'M17.11'],
        'Acute Maternity': ['O80', 'O34.21'],
        'Acute Rehab': ['I63.9', 'G81.91'],
        'Skilled': ['M84.50XA', 'I69.391'],
        'Residential Substance Abuse': ['F10.20', 'F11.20'],
        'Residential Psychiatric': ['F32.9', 'F20.9']
    }
    return random.choice(codes.get(review_type, ['R69']))

def get_rate(review_type):
    rates = {
        'Acute Medical': 3878, 'Acute Surgical': 3878, 'Acute Maternity': 3878,
        'Acute Rehab': 2566, 'LTAC': 2566, 'Skilled': 1050,
        'Residential Substance Abuse': 1155, 'Residential Psychiatric': 963
    }
    return rates.get(review_type, 0)

print("="*60)
print("Generating Extended Synthetic UM Data for Q1 2024")
print("="*60)

# 1. Inpatient Services
quarter_start = datetime(2024, 1, 1)
quarter_end = datetime(2024, 3, 31)
inpatient_cases = []

review_types = ['Acute Medical', 'Acute Surgical', 'Acute Maternity', 'Acute Rehab',
                'LTAC', 'Skilled', 'Residential Substance Abuse', 'Residential Psychiatric']
weights = [30, 25, 8, 10, 5, 12, 5, 5]
alos = {'Acute Medical': (5.5, 2), 'Acute Surgical': (4.7, 1.5), 'Acute Maternity': (2.5, 0.8),
        'Acute Rehab': (13, 3), 'LTAC': (15, 4), 'Skilled': (18, 5),
        'Residential Substance Abuse': (23, 4), 'Residential Psychiatric': (20, 5)}

for i in range(125):
    case_id = 1000 + i
    review_type = random.choices(review_types, weights=weights)[0]
    mean, std = alos[review_type]
    los = max(1, int(random.normalvariate(mean, std)))

    admit_date = quarter_start + timedelta(days=random.randint(0, 89))
    discharge_date = admit_date + timedelta(days=los)
    if discharge_date > quarter_end:
        discharge_date = quarter_end

    status = random.choices(['Complete', 'Denied', 'Technically Denied', 'Cancelled'],
                           weights=[82, 8, 5, 5])[0]

    if status == 'Complete':
        req_days, cert_days, cert_admits = los, los, 1
    elif status in ['Denied', 'Technically Denied']:
        denied = random.randint(1, 3)
        req_days, cert_days, cert_admits = los + denied, los, 1
    else:
        req_days, cert_days, cert_admits = los, 0, 0
        discharge_date = None

    approved = (discharge_date - timedelta(days=1)) if discharge_date else admit_date

    inpatient_cases.append({
        'DATA_SOURCE': 'SYNTHETIC - FOR TESTING ONLY',
        'GENERATED_DATE': datetime.now().isoformat(),
        'Case_ID': case_id,
        'Member_ID': f'SYN{10000 + case_id}',
        'Member_Name': generate_name(),
        'Review_Type': review_type,
        'Type_of_Service': map_service_type(review_type),
        'Facility_Name': generate_facility_name(review_type),
        'Admit_Date': admit_date.strftime('%Y-%m-%d'),
        'Discharge_Date': discharge_date.strftime('%Y-%m-%d') if discharge_date else None,
        'Approved_End_Date': approved.strftime('%Y-%m-%d'),
        'Requested_Admits': 1,
        'Certified_Admits': cert_admits,
        'Requested_Days': req_days,
        'Certified_Days': cert_days,
        'Case_Status': status,
        'Primary_Diagnosis_Code': select_diagnosis_code(review_type)
    })

inpatient_df = pd.DataFrame(inpatient_cases)
inpatient_df.to_excel('SYNTHETIC_Inpatient_Services_Q1_2024.xlsx', index=False)
print(f"[OK] [1/9] Inpatient Services: {len(inpatient_df)} cases")

# 2. Avoided Days
avoided = inpatient_df[inpatient_df['Case_Status'].isin(['Denied', 'Technically Denied'])].copy()
avoided['Denied_Days'] = avoided['Requested_Days'] - avoided['Certified_Days']
avoided['System_Calculated_Savings'] = avoided.apply(
    lambda r: r['Denied_Days'] * get_rate(r['Review_Type']) if random.random() < 0.7 else None,
    axis=1
)
avoided = avoided[['DATA_SOURCE', 'GENERATED_DATE', 'Case_ID', 'Member_ID',
                   'Review_Type', 'Type_of_Service', 'Denied_Days', 'Case_Status',
                   'System_Calculated_Savings']]
avoided.rename(columns={'Case_Status': 'Denial_Classification'}, inplace=True)
avoided.to_excel('SYNTHETIC_Inpatient_Avoided_Days_Q1_2024.xlsx', index=False)
print(f"[OK] [2/9] Avoided Days: {len(avoided)} denied cases")

# 3. Outpatient Services
outpatient_cases = []
for i in range(200):
    case_id = 5000 + i
    review_type = random.choices(
        ['Imaging', 'Procedures', 'DME', 'PHP Substance Abuse', 'IOP Psych', 'Home Health Care'],
        weights=[25, 20, 15, 10, 10, 5]
    )[0]

    service_date = quarter_start + timedelta(days=random.randint(0, 89))
    units = random.randint(1, 10)
    status = random.choices(['Approved', 'Denied'], weights=[70, 30])[0]

    if status == 'Approved':
        cert_units, denied_units = units, 0
    else:
        denied_units = random.randint(1, units)
        cert_units = units - denied_units

    outpatient_cases.append({
        'DATA_SOURCE': 'SYNTHETIC - FOR TESTING ONLY',
        'GENERATED_DATE': datetime.now().isoformat(),
        'Case_ID': case_id,
        'Member_ID': f'SYN{20000 + case_id}',
        'Member_Name': generate_name(),
        'Review_Type': review_type,
        'Service_Type': review_type,
        'Service_Date': service_date.strftime('%Y-%m-%d'),
        'Procedure_Code': random.choice(['70551', '72148', 'G0299', '97110']),
        'Requested_Units': units,
        'Certified_Units': cert_units,
        'Denied_Units': denied_units,
        'Case_Status': status
    })

outpatient_df = pd.DataFrame(outpatient_cases)
outpatient_df.to_excel('SYNTHETIC_Outpatient_Services_Q1_2024.xlsx', index=False)
print(f"[OK] [3/9] Outpatient Services: {len(outpatient_df)} cases")

# 4. Enrollment
enrollment_df = pd.DataFrame([
    {'DATA_SOURCE': 'SYNTHETIC - FOR TESTING ONLY',
     'GENERATED_DATE': datetime.now().isoformat(),
     'Year': 2024, 'Month': m,
     'Subscriber_Count': 2000 + m*10,
     'Total_Members_With_Dependents': 4600 + m*23}
    for m in [1, 2, 3]
])
enrollment_df.to_excel('SYNTHETIC_Enrollment_Q1_2024.xlsx', index=False)
print(f"[OK] [4/9] Enrollment: {len(enrollment_df)} months")

# ============================================================================
# NEW DATASETS - Extended Version
# ============================================================================

# 5. Rate Tables (CSV)
print("\n" + "="*60)
print("Generating NEW datasets...")
print("="*60)

rate_tables = []

# Inpatient rates
inpatient_rates = [
    {'Rate_Category': 'Inpatient', 'Review_Type': 'Acute Medical', 'Rate_Per_Day': 3878.00, 'Effective_Date': '2023-01-01'},
    {'Rate_Category': 'Inpatient', 'Review_Type': 'Acute Surgical', 'Rate_Per_Day': 3878.00, 'Effective_Date': '2023-01-01'},
    {'Rate_Category': 'Inpatient', 'Review_Type': 'Acute Maternity', 'Rate_Per_Day': 3878.00, 'Effective_Date': '2023-01-01'},
    {'Rate_Category': 'Inpatient', 'Review_Type': 'Acute Rehab', 'Rate_Per_Day': 2566.00, 'Effective_Date': '2023-01-01'},
    {'Rate_Category': 'Inpatient', 'Review_Type': 'LTAC', 'Rate_Per_Day': 2566.00, 'Effective_Date': '2023-01-01'},
    {'Rate_Category': 'Inpatient', 'Review_Type': 'Skilled', 'Rate_Per_Day': 1050.00, 'Effective_Date': '2023-01-01'},
    {'Rate_Category': 'Inpatient', 'Review_Type': 'Residential Substance Abuse', 'Rate_Per_Day': 1155.00, 'Effective_Date': '2023-01-01'},
    {'Rate_Category': 'Inpatient', 'Review_Type': 'Residential Psychiatric', 'Rate_Per_Day': 963.00, 'Effective_Date': '2023-01-01'},
]

# Outpatient rates
outpatient_rates = [
    {'Rate_Category': 'Outpatient', 'Service_Type': 'IOP Psych', 'Rate_Per_Unit': 374.00, 'Effective_Date': '2023-01-01'},
    {'Rate_Category': 'Outpatient', 'Service_Type': 'IOP Substance Abuse', 'Rate_Per_Unit': 422.00, 'Effective_Date': '2023-01-01'},
    {'Rate_Category': 'Outpatient', 'Service_Type': 'PHP Psych', 'Rate_Per_Unit': 570.00, 'Effective_Date': '2023-01-01'},
    {'Rate_Category': 'Outpatient', 'Service_Type': 'PHP Substance Abuse', 'Rate_Per_Unit': 1259.00, 'Effective_Date': '2023-01-01'},
    {'Rate_Category': 'Outpatient', 'Service_Type': 'Home Health Care (G0299)', 'Rate_Per_Unit': 200.00, 'Effective_Date': '2023-01-01'},
    {'Rate_Category': 'Outpatient', 'Service_Type': 'Ambulance Ground', 'Rate_Per_Unit': 1820.00, 'Effective_Date': '2023-01-01'},
]

rate_tables_df = pd.DataFrame(inpatient_rates + outpatient_rates)
rate_tables_df['DATA_SOURCE'] = 'SYNTHETIC - FOR TESTING ONLY'
rate_tables_df['GENERATED_DATE'] = datetime.now().isoformat()
rate_tables_df.to_csv('SYNTHETIC_Rate_Tables.csv', index=False)
print(f"[OK] [5/9] Rate Tables: {len(rate_tables_df)} rates")

# 6. ICD-10 Chapter Mapping (CSV)
icd10_mapping = []

# Map diagnosis codes used in inpatient data to ICD-10 chapters
diagnosis_mappings = [
    {'ICD10_Code': 'I21.9', 'Description': 'Acute myocardial infarction, unspecified', 'Chapter_Number': 9, 'Chapter_Title': 'Diseases of the circulatory system', 'Category': 'I00-I99'},
    {'ICD10_Code': 'I50.9', 'Description': 'Heart failure, unspecified', 'Chapter_Number': 9, 'Chapter_Title': 'Diseases of the circulatory system', 'Category': 'I00-I99'},
    {'ICD10_Code': 'J44.1', 'Description': 'COPD with acute exacerbation', 'Chapter_Number': 10, 'Chapter_Title': 'Diseases of the respiratory system', 'Category': 'J00-J99'},
    {'ICD10_Code': 'J18.9', 'Description': 'Pneumonia, unspecified organism', 'Chapter_Number': 10, 'Chapter_Title': 'Diseases of the respiratory system', 'Category': 'J00-J99'},
    {'ICD10_Code': 'S72.001A', 'Description': 'Fracture of unspecified part of neck of right femur, initial', 'Chapter_Number': 19, 'Chapter_Title': 'Injury, poisoning and certain other consequences of external causes', 'Category': 'S00-T88'},
    {'ICD10_Code': 'K40.90', 'Description': 'Unilateral inguinal hernia, unspecified', 'Chapter_Number': 11, 'Chapter_Title': 'Diseases of the digestive system', 'Category': 'K00-K95'},
    {'ICD10_Code': 'M17.11', 'Description': 'Unilateral primary osteoarthritis, right knee', 'Chapter_Number': 13, 'Chapter_Title': 'Diseases of the musculoskeletal system', 'Category': 'M00-M99'},
    {'ICD10_Code': 'O80', 'Description': 'Encounter for full-term uncomplicated delivery', 'Chapter_Number': 15, 'Chapter_Title': 'Pregnancy, childbirth and the puerperium', 'Category': 'O00-O9A'},
    {'ICD10_Code': 'O34.21', 'Description': 'Maternal care for scar from previous cesarean delivery', 'Chapter_Number': 15, 'Chapter_Title': 'Pregnancy, childbirth and the puerperium', 'Category': 'O00-O9A'},
    {'ICD10_Code': 'I63.9', 'Description': 'Cerebral infarction, unspecified', 'Chapter_Number': 9, 'Chapter_Title': 'Diseases of the circulatory system', 'Category': 'I00-I99'},
    {'ICD10_Code': 'G81.91', 'Description': 'Hemiplegia, unspecified affecting right dominant side', 'Chapter_Number': 6, 'Chapter_Title': 'Diseases of the nervous system', 'Category': 'G00-G99'},
    {'ICD10_Code': 'M84.50XA', 'Description': 'Pathological fracture in neoplastic disease, unspecified site', 'Chapter_Number': 13, 'Chapter_Title': 'Diseases of the musculoskeletal system', 'Category': 'M00-M99'},
    {'ICD10_Code': 'I69.391', 'Description': 'Dysphagia following cerebral infarction', 'Chapter_Number': 9, 'Chapter_Title': 'Diseases of the circulatory system', 'Category': 'I00-I99'},
    {'ICD10_Code': 'F10.20', 'Description': 'Alcohol dependence, uncomplicated', 'Chapter_Number': 5, 'Chapter_Title': 'Mental, Behavioral and Neurodevelopmental disorders', 'Category': 'F01-F99'},
    {'ICD10_Code': 'F11.20', 'Description': 'Opioid dependence, uncomplicated', 'Chapter_Number': 5, 'Chapter_Title': 'Mental, Behavioral and Neurodevelopmental disorders', 'Category': 'F01-F99'},
    {'ICD10_Code': 'F32.9', 'Description': 'Major depressive disorder, single episode, unspecified', 'Chapter_Number': 5, 'Chapter_Title': 'Mental, Behavioral and Neurodevelopmental disorders', 'Category': 'F01-F99'},
    {'ICD10_Code': 'F20.9', 'Description': 'Schizophrenia, unspecified', 'Chapter_Number': 5, 'Chapter_Title': 'Mental, Behavioral and Neurodevelopmental disorders', 'Category': 'F01-F99'},
    {'ICD10_Code': 'R69', 'Description': 'Illness, unspecified', 'Chapter_Number': 18, 'Chapter_Title': 'Symptoms, signs and abnormal clinical and laboratory findings', 'Category': 'R00-R99'},
]

icd10_df = pd.DataFrame(diagnosis_mappings)
icd10_df['DATA_SOURCE'] = 'SYNTHETIC - FOR TESTING ONLY'
icd10_df['GENERATED_DATE'] = datetime.now().isoformat()
icd10_df.to_csv('SYNTHETIC_ICD10_Chapter_Mapping.csv', index=False)
print(f"[OK] [6/9] ICD-10 Mapping: {len(icd10_df)} diagnosis codes")

# 7. UM Fees (Excel)
um_fees = []

# Calculate fees based on review counts
inpatient_count = len(inpatient_df)
outpatient_count = len(outpatient_df)

um_fees_data = [
    {'Quarter': 'Q1', 'Year': 2024, 'Review_Category': 'Inpatient', 'Total_Reviews': inpatient_count, 'Fee_Per_Review': 125.00, 'Total_Fees': inpatient_count * 125.00},
    {'Quarter': 'Q1', 'Year': 2024, 'Review_Category': 'Outpatient', 'Total_Reviews': outpatient_count, 'Fee_Per_Review': 75.00, 'Total_Fees': outpatient_count * 75.00},
]

um_fees_df = pd.DataFrame(um_fees_data)
um_fees_df['DATA_SOURCE'] = 'SYNTHETIC - FOR TESTING ONLY'
um_fees_df['GENERATED_DATE'] = datetime.now().isoformat()

# Calculate grand total
total_fees = um_fees_df['Total_Fees'].sum()
um_fees_df.to_excel('SYNTHETIC_UM_Fees_Q1_2024.xlsx', index=False)
print(f"[OK] [7/9] UM Fees: ${total_fees:,.2f} total")

# 8. Readmissions (Excel)
readmissions = []

# Get completed inpatient cases with discharge dates
completed_cases = inpatient_df[
    (inpatient_df['Case_Status'] == 'Complete') &
    (inpatient_df['Discharge_Date'].notna())
].copy()

# Generate readmissions for ~12% of completed cases
readmit_count = int(len(completed_cases) * 0.12)
readmit_cases = completed_cases.sample(n=readmit_count, random_state=42)

for idx, original_case in readmit_cases.iterrows():
    original_discharge = datetime.strptime(original_case['Discharge_Date'], '%Y-%m-%d')

    # 30% within 30 days, 70% between 31-60 days
    if random.random() < 0.3:
        days_between = random.randint(1, 30)
    else:
        days_between = random.randint(31, 60)

    readmit_date = original_discharge + timedelta(days=days_between)

    # Don't exceed quarter end
    if readmit_date > quarter_end:
        continue

    # Generate new case ID for readmission
    readmit_case_id = 8000 + len(readmissions)

    # 30% same diagnosis category, 70% different
    diagnosis_related = random.random() < 0.3

    readmissions.append({
        'DATA_SOURCE': 'SYNTHETIC - FOR TESTING ONLY',
        'GENERATED_DATE': datetime.now().isoformat(),
        'Original_Case_ID': original_case['Case_ID'],
        'Readmit_Case_ID': readmit_case_id,
        'Member_ID': original_case['Member_ID'],
        'Member_Name': original_case['Member_Name'],
        'Original_Admit_Date': original_case['Admit_Date'],
        'Original_Discharge_Date': original_case['Discharge_Date'],
        'Readmit_Date': readmit_date.strftime('%Y-%m-%d'),
        'Days_Between': days_between,
        'Within_30_Days': 'Yes' if days_between <= 30 else 'No',
        'Original_Diagnosis': original_case['Primary_Diagnosis_Code'],
        'Diagnosis_Related': 'Yes' if diagnosis_related else 'No',
        'Potentially_Preventable': 'Yes' if (days_between <= 30 and diagnosis_related) else 'No'
    })

readmissions_df = pd.DataFrame(readmissions)
readmissions_df.to_excel('SYNTHETIC_Readmissions_Q1_2024.xlsx', index=False)
print(f"[OK] [8/9] Readmissions: {len(readmissions_df)} readmissions ({len(readmissions_df[readmissions_df['Within_30_Days']=='Yes'])} within 30 days)")

# 9. Case Management Status (Excel)
case_management = []

# Pool of case manager names (reuse across cases)
case_managers = [generate_name() for _ in range(5)]

# Select ~25% of inpatient cases for case management
cm_count = int(len(inpatient_df) * 0.25)
cm_cases = inpatient_df.sample(n=cm_count, random_state=42)

program_types = ['Disease Management', 'Discharge Planning', 'High Risk', 'Chronic Care', 'Post-Acute Care']

for idx, case in cm_cases.iterrows():
    # Date identified = admit date or shortly after
    if case['Admit_Date']:
        identified_date = datetime.strptime(case['Admit_Date'], '%Y-%m-%d')
        identified_date += timedelta(days=random.randint(0, 3))
    else:
        continue

    # 70% engaged, 20% rejected, 10% pending
    status_choice = random.choices(['Engaged', 'Rejected', 'Pending'], weights=[70, 20, 10])[0]

    if status_choice == 'Engaged':
        # Engaged 1-5 days after identified
        engaged_date = identified_date + timedelta(days=random.randint(1, 5))

        # 60% closed, 40% still open
        if random.random() < 0.6:
            # Closed 20-60 days after engagement
            close_date = engaged_date + timedelta(days=random.randint(20, 60))
            if close_date > datetime.now():
                close_date = None
                case_status = 'Open'
            else:
                case_status = 'Closed'
        else:
            close_date = None
            case_status = 'Open'
    elif status_choice == 'Rejected':
        engaged_date = None
        # Rejected 3-10 days after identified
        close_date = identified_date + timedelta(days=random.randint(3, 10))
        case_status = 'Rejected by Member'
    else:
        engaged_date = None
        close_date = None
        case_status = 'Pending'

    days_open = (close_date - identified_date).days if close_date else (datetime.now() - identified_date).days

    case_management.append({
        'DATA_SOURCE': 'SYNTHETIC - FOR TESTING ONLY',
        'GENERATED_DATE': datetime.now().isoformat(),
        'Case_ID': case['Case_ID'],
        'Member_ID': case['Member_ID'],
        'Member_Name': case['Member_Name'],
        'Date_Identified': identified_date.strftime('%Y-%m-%d'),
        'Engaged_Date': engaged_date.strftime('%Y-%m-%d') if engaged_date else None,
        'Case_Closed_Date': close_date.strftime('%Y-%m-%d') if close_date else None,
        'Days_Open': days_open,
        'Case_Status': case_status,
        'Program_Type': random.choice(program_types),
        'Case_Manager_Name': random.choice(case_managers),
        'Intervention_Type': random.choice(['Care Coordination', 'Medication Management', 'Home Health Setup', 'SNF Placement', 'Education']),
        'Outcome': random.choice(['Improved', 'Stable', 'Declined']) if case_status == 'Closed' else None
    })

case_management_df = pd.DataFrame(case_management)
case_management_df.to_excel('SYNTHETIC_Case_Management_Status_Q1_2024.xlsx', index=False)
print(f"[OK] [9/9] Case Management: {len(case_management_df)} members ({len(case_management_df[case_management_df['Case_Status']=='Engaged'])} engaged)")

print("\n" + "="*60)
print("[OK] COMPLETE! 9 synthetic UM data files created:")
print("="*60)
print("   ORIGINAL 4 FILES:")
print("   1. SYNTHETIC_Inpatient_Services_Q1_2024.xlsx")
print("   2. SYNTHETIC_Inpatient_Avoided_Days_Q1_2024.xlsx")
print("   3. SYNTHETIC_Outpatient_Services_Q1_2024.xlsx")
print("   4. SYNTHETIC_Enrollment_Q1_2024.xlsx")
print("\n   NEW 5 FILES:")
print("   5. SYNTHETIC_Rate_Tables.csv")
print("   6. SYNTHETIC_ICD10_Chapter_Mapping.csv")
print("   7. SYNTHETIC_UM_Fees_Q1_2024.xlsx")
print("   8. SYNTHETIC_Readmissions_Q1_2024.xlsx")
print("   9. SYNTHETIC_Case_Management_Status_Q1_2024.xlsx")
print("\n[!!]  All data is SYNTHETIC - FOR TESTING ONLY")
print("="*60)
