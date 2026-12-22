"""100-item end-to-end ingestion & RAG evaluation benchmark for Family Brain.

Targets the isolated DEV instance (`brain-staging.example.com`) by default so
production `family_brain` is never touched.

Usage:
    python scripts/benchmark_100.py
    python scripts/benchmark_100.py --eval-only   # Re-run the 8 eval queries without re-ingesting
"""

from __future__ import annotations

import argparse
import concurrent.futures
import statistics
import time
from dataclasses import dataclass
from typing import Any

import httpx

DEFAULT_BASE_URL = "http://192.0.2.10"
DEFAULT_HOST_HEADER = "brain-staging.example.com"
BENCHMARK_TAG = "benchmark-poc-100"


def make_simple_pdf(lines: list[str]) -> bytes:
    """Create a valid minimal single-page PDF 1.4 readable by pypdf."""
    def esc(s: str) -> str:
        return s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")

    text_ops = ["BT", "/F1 11 Tf", "50 750 Td", "15 TL"]
    for idx, line in enumerate(lines):
        if idx == 0:
            text_ops.append(f"({esc(line)}) Tj")
        else:
            text_ops.append(f"T* ({esc(line)}) Tj")
    text_ops.append("ET")
    stream = "\n".join(text_ops).encode("latin-1", errors="replace")

    objects = [
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n",
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n",
        (
            b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >> endobj\n"
        ),
        b"4 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n",
        (
            f"5 0 obj << /Length {len(stream)} >> stream\n".encode("ascii")
            + stream
            + b"\nendstream endobj\n"
        ),
    ]

    pdf = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = [0]
    for obj in objects:
        offsets.append(len(pdf))
        pdf.extend(obj)
    xref_pos = len(pdf)
    pdf.extend(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
    pdf.extend(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        pdf.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    pdf.extend(
        (
            f"trailer << /Size {len(objects) + 1} /Root 1 0 R >>\n"
            f"startxref\n{xref_pos}\n%%EOF\n"
        ).encode("ascii")
    )
    return bytes(pdf)


def build_dataset() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Return (90 notes, 10 file uploads) = 100 total realistic household records."""
    notes: list[dict[str, Any]] = [
        # --- Medical / Dental (with deliberate temporal & alias distractors) ---
        {
            "title": "Alex 2023 Annual Checkup",
            "text": "Alex went to see Dr. Mark Henderson at Valley Family Medicine on 2023-04-10 for his annual physical. Labs looked fine and vitamin D was slightly low, recommended 2000 IU daily.",
        },
        {
            "title": "Dermatology Visit",
            "text": "your-org had a routine dermatology skin check with Dr. Sarah Cho on 2024-06-18 at ClearSkin Dermatology. All clear, follow up in 2 years.",
        },
        {
            "title": "Urgent Care Sinus Infection",
            "text": "your-org went to City Urgent Care on 2025-02-14 with a bad sinus infection and fever. Dr. Daniel Kim prescribed Amoxicillin 500mg three times daily for 10 days.",
        },
        {
            "title": "Alex Dental Cleaning 2025",
            "text": "Alex Demo had his 6-month dental cleaning and X-rays with Dr. Morales at BrightSmile Dental on 2025-09-05. No cavities found.",
        },
        {
            "title": "Cancelled Follow-up Call",
            "text": "Oakwood Primary Care called on 2026-10-03 to say Alex's optional follow-up consultation with Dr. Patel scheduled for Oct 10 was cancelled due to a scheduling conflict and has not been rebooked yet.",
        },
        {
            "title": "Sam Annual Wellness Visit",
            "text": "Nushi went to her primary care doctor Dr. Evelyn Park on 2026-11-12 at Summit Health for her annual physical and thyroid panel. Everything came back normal.",
        },
        {
            "title": "Sam Dental Checkup 2026",
            "text": "Sam went to BrightSmile Dental on 2026-03-19 for a routine cleaning with Dr. Morales. Recommended flossing around upper left molar.",
        },
        {
            "title": "Sam Eye Exam",
            "text": "Nushii had her annual eye exam at VisionWorks on 2025-11-08. Prescription stayed -2.25 left, -2.00 right. Ordered 6 months of daily contacts.",
        },
        {
            "title": "Alex Eye Exam 2024",
            "text": "Alex updated his glasses prescription at Costco Optical on 2024-09-21. Mild astigmatism in right eye, ordered backup sunglasses.",
        },
        {
            "title": "Sam Allergy Clinic",
            "text": "Sam saw Dr. Gomez at Metro Allergy on 2024-04-04 for spring pollen allergies. Started Flonase daily during April and May.",
        },
        {
            "title": "Alex Dental Cleaning 2026",
            "text": "Alex went to BrightSmile Dental on 2026-04-08 for his spring dental cleaning. Hygienist Rachel said gums look great.",
        },
        {
            "title": "Sam Flu Shot 2025",
            "text": "Nushi got her seasonal flu shot at CVS Pharmacy on Main Street on 2025-10-18. Free with insurance.",
        },
        {
            "title": "Alex Physical Therapy 2024",
            "text": "Alex completed 4 sessions of physical therapy at MotionPT for mild lower back stiffness ending 2024-11-22. Daily stretches helped a lot.",
        },
        {
            "title": "Pharmacy Refill Note",
            "text": "Picked up Sam's cetirizine allergy refill at Walgreens on 2026-05-02. Copay was $10.",
        },
        {
            "title": "Health Insurance Card Update",
            "text": "New 2026 BlueCross PPO member ID cards arrived on 2026-01-04. Deductible is $1,500 individual / $3,000 family. Group number BC-88412.",
        },
        # --- Pets: Buddy & Veer (with aliases & recent vet distractor) ---
        {
            "title": "Buddy 2024 Vet Visit",
            "text": "Buddy went to Paws & Claws Vet Clinic on 2024-05-11 for her annual wellness exam and 1-year rabies booster. Weight was 46 lbs.",
        },
        {
            "title": "Mapley Rabies Booster 2025",
            "text": "Mapley got her 3-year rabies vaccination (valid through May 2028) and Bordetella booster at Paws & Claws Vet Clinic on 2025-05-19. Vet was Dr. Ortiz. Total cost was $148.",
        },
        {
            "title": "Buddy Limping Vet Check",
            "text": "Took Buddy Sugar to Paws & Claws Vet Clinic on 2026-11-18 because she was limping slightly on her back left paw after chasing squirrels. Dr. Ortiz diagnosed a mild soft-tissue sprain and recommended 5 days of rest.",
        },
        {
            "title": "Veer Annual Wellness 2026",
            "text": "Vedu had his annual wellness checkup and heartworm test (negative) at Paws & Claws Vet Clinic on 2026-04-02 with Dr. Ortiz. Picked up a 6-month supply of Simparica Trio for $165.",
        },
        {
            "title": "Veer Ear Infection 2025",
            "text": "Veedu had a minor right ear yeast infection checked on 2025-08-14 at Paws & Claws Vet Clinic. Applied Posatex drops for 7 days and it cleared right up.",
        },
        {
            "title": "Buddy Microchip Registration",
            "text": "Confirmed Buddy Demo microchip #985112004519823 is registered with HomeAgain under Alex and Sam's cell numbers on 2023-07-12.",
        },
        {
            "title": "Veer Microchip Registration",
            "text": "Updated Veer microchip #985112007891204 contact address in PetLink on 2024-02-09.",
        },
        {
            "title": "Pet Food Switch",
            "text": "Switched Buddy and Veer to Purina Pro Plan Sensitive Skin & Stomach Salmon on 2025-03-10. Autoship every 5 weeks from Chewy ($72/bag).",
        },
        {
            "title": "Buddy Grooming Oct 2026",
            "text": "Buddy Sugar got a bath, nail trim, and de-shedding treatment at Bark & Bubbles Grooming on 2026-10-15. Cost $85 plus $15 tip.",
        },
        {
            "title": "Veer Grooming Sept 2026",
            "text": "Vedu went to Bark & Bubbles Grooming on 2026-09-12 for bath and nail grind. Groomer said his coat looked super healthy.",
        },
        {
            "title": "Pet Boarding Thanksgiving 2025",
            "text": "Boarded Buddy and Veer at Happy Tails Kennel from 2025-11-26 to 2025-11-30 while visiting family. Total bill was $420.",
        },
        {
            "title": "Buddy Dental Cleaning 2025",
            "text": "Buddy had a routine veterinary dental cleaning under anesthesia at Paws & Claws Vet Clinic on 2025-06-24. No extractions needed, cost $510.",
        },
        {
            "title": "Veer Allergy Chews",
            "text": "Started giving Veer one Zesty Paws Aller-Immune chew daily on 2026-06-05 to help with itchy paws during summer.",
        },
        # --- Car Maintenance (2026 aggregation test + 2023-2025 distractors) ---
        {
            "title": "Subaru Oil Change Jan 2026",
            "text": "Subaru Outback synthetic oil change and tire rotation at Precision Auto on 2026-01-20 at 48,210 miles. Total cost: $112.50.",
        },
        {
            "title": "Subaru Inspection and Filters Sept 2026",
            "text": "Replaced cabin air filter, installed new Bosch wiper blades, and passed state safety inspection on the Subaru Outback on 2026-09-28 at Precision Auto. Total paid: $87.50.",
        },
        {
            "title": "Subaru New Tires 2025",
            "text": "Installed 4 Michelin CrossClimate2 tires on the Subaru Outback at Discount Tire on 2025-07-15 at 44,100 miles. Paid $980 with road hazard warranty.",
        },
        {
            "title": "Subaru Battery Replacement 2024",
            "text": "Replaced dead 12V battery in the Subaru Outback with an Interstate AGM battery from Costco on 2024-12-08. Cost $195, 36-month warranty.",
        },
        {
            "title": "Subaru 30k Service 2024",
            "text": "Completed 30,000-mile maintenance on Subaru Outback at dealership on 2024-03-14 (oil, brake fluid flush, differential fluid). Cost $460.",
        },
        {
            "title": "Subaru Oil Change Aug 2025",
            "text": "Synthetic oil change on Subaru Outback at Precision Auto on 2025-08-09 at 44,950 miles. Paid $98.",
        },
        {
            "title": "Auto Insurance Renewal 2026",
            "text": "Renewed 6-month GEICO auto policy on 2026-06-01 for $742. Comprehensive deductible $500, collision deductible $1,000.",
        },
        {
            "title": "Car Registration 2026",
            "text": "Renewed Subaru Outback state license plate registration online on 2026-04-28 for $92. Sticker placed on rear plate.",
        },
        {
            "title": "Windshield Chip Repair 2023",
            "text": "Safelite repaired a small rock chip on the passenger side of the Subaru windshield on 2023-10-19. Covered 100% by insurance.",
        },
        {
            "title": "Spare Key Fob Battery",
            "text": "Replaced CR2032 battery in both Subaru key fobs on 2026-02-11. Extra batteries are in the kitchen junk drawer.",
        },
        # --- Home Maintenance & House Facts (needle-in-a-haystack facts) ---
        {
            "title": "Furnace Service and Filter Spec",
            "text": "Apex HVAC performed our fall furnace tune-up on 2024-11-03. Technician Miguel noted our Carrier furnace takes 16x25x4 MERV 11 filters and should be replaced every 6 months.",
        },
        {
            "title": "Living Room Paint Details",
            "text": "Painted the living room and hallway on 2024-05-26 using Sherwin-Williams Alabaster (SW 7008) in eggshell finish. Leftover half-gallon is stored in the basement utility shelf.",
        },
        {
            "title": "Primary Bedroom Paint Color",
            "text": "Painted the primary bedroom on 2025-04-12 using Benjamin Moore Sea Salt (CSP-95) matte finish. Trim is Chantilly Lace semi-gloss.",
        },
        {
            "title": "Water Heater Flush 2026",
            "text": "Alex flushed the Bradford White 50-gallon gas water heater and checked the anode rod on 2026-03-07. No sediment issues.",
        },
        {
            "title": "AC Tune-Up Spring 2026",
            "text": "Apex HVAC serviced the central air conditioner on 2026-05-21. Cleaned condenser coils and verified refrigerant pressures were normal ($129).",
        },
        {
            "title": "Gutter Cleaning Fall 2025",
            "text": "ClearFlow Gutters cleaned all second-story gutters and flushed downspouts on 2025-11-15 for $185.",
        },
        {
            "title": "Roof Inspection 2025",
            "text": "Summit Roofing inspected the roof after the spring windstorm on 2025-04-22. Replaced 3 loose ridge shingles and sealed two vent boots ($275).",
        },
        {
            "title": "Garage Door Spring Repair",
            "text": "Precision Overhead Door replaced both torsion springs on the 2-car garage door on 2025-01-29. Cost $410, includes 5-year parts warranty.",
        },
        {
            "title": "Kitchen Faucet Replacement",
            "text": "Installed a Moen Arbor brushed nickel pull-down kitchen faucet on 2024-08-17. Receipt saved for lifetime cartridge warranty.",
        },
        {
            "title": "Dishwasher Filter Cleaning",
            "text": "Cleaned the Bosch 800 Series dishwasher mesh filter and ran an Affresh tablet cycle on 2026-07-04.",
        },
        {
            "title": "Refrigerator Water Filter",
            "text": "Replaced the LG refrigerator water filter (model LT1000P) on 2026-08-01. Next replacement due around Feb 2027.",
        },
        {
            "title": "Furnace Filter Swap Spring 2026",
            "text": "Swapped in a fresh Honeywell furnace air filter on 2026-05-01. Bought a 2-pack from Home Depot so one spare is still in the basement.",
        },
        {
            "title": "Sump Pump Backup Battery",
            "text": "Tested the basement sump pump and replaced the marine backup battery on 2025-09-14. Cost $168 at Batteries Plus.",
        },
        {
            "title": "Dryer Vent Cleaning 2025",
            "text": "Had LintBusters clean out the full dryer exhaust duct to the exterior wall on 2025-10-04 ($135).",
        },
        {
            "title": "Lawn Aeration Fall 2025",
            "text": "GreenYard Lawn Care core-aerated and overseeded the backyard with tall fescue blend on 2025-09-27 ($195).",
        },
        {
            "title": "Sprinkler Blowout 2025",
            "text": "Winterized and blew out the 6-zone lawn irrigation system on 2025-10-25 with AquaTurf ($85).",
        },
        {
            "title": "Sprinkler Startup 2026",
            "text": "Turned on lawn sprinklers on 2026-04-18 and replaced one broken pop-up head in Zone 3 near the buddy tree.",
        },
        {
            "title": "Smoke Detector Batteries",
            "text": "Replaced 9V backup batteries in all 6 hallway and bedroom smoke/CO detectors on 2026-03-08 (Daylight Saving Time).",
        },
        {
            "title": "Deck Staining 2024",
            "text": "Power washed and stained the back cedar deck on 2024-07-06 using Cabot Australian Timber Oil in Honey Teak.",
        },
        {
            "title": "Plumber Kitchen Drain",
            "text": "Roto-Rooter snaked a slow kitchen sink P-trap blockage on 2023-11-12 ($215). Recommended avoiding coffee grounds in the disposal.",
        },
        {
            "title": "Pest Control Quarterly",
            "text": "Orkin completed quarterly exterior perimeter barrier spray on 2026-07-19. Pet-safe once dry after 30 minutes.",
        },
        {
            "title": "Smart Thermostat Schedule",
            "text": "Configured Ecobee thermostat on 2025-12-01: heat 68F daytime, 64F sleep; cool 73F daytime, 70F sleep.",
        },
        {
            "title": "Water Softener Salt",
            "text": "Added 3 bags of Morton Clean & Protect water softener salt pellets on 2026-09-03.",
        },
        {
            "title": "Exterior House Hose Bib",
            "text": "Shut off interior isolation valve for the front and back outdoor hose spigots on 2026-11-01 before first hard freeze.",
        },
        {
            "title": "Basement Dehumidifier",
            "text": "Bought a Midea Cube 50-pint dehumidifier for the basement on 2025-06-11 ($239) and connected continuous drain hose to floor drain.",
        },
        {
            "title": "Tree Trimming 2024",
            "text": "ArborCare trimmed dead oak branches overhanging the back fence on 2024-09-09 ($650).",
        },
        # --- Finance, Utilities, Warranties & Subscriptions ---
        {
            "title": "Homeowners Insurance 2026",
            "text": "Renewed Amica homeowners policy on 2026-02-01. Annual premium $1,840, wind/hail deductible 1%.",
        },
        {
            "title": "Property Tax First Half 2026",
            "text": "Confirmed county property tax installment #1 ($2,940) was paid via mortgage escrow on 2026-05-15.",
        },
        {
            "title": "Fiber Internet Upgrade",
            "text": "Upgraded home fiber internet to 1 Gbps symmetrical with Frontier on 2025-02-20 ($69.99/mo). ONT mounted in basement rack.",
        },
        {
            "title": "NAS Parity Check",
            "text": "NAS NAS completed quarterly 14TB parity check on 2026-10-01 with 0 sync errors in 18 hours.",
        },
        {
            "title": "Proxmox Host RAM Upgrade",
            "text": "Upgraded Proxmox server to 64GB DDR4 ECC RAM on 2025-11-20. Memtest86 passed 4 full passes.",
        },
        {
            "title": "Tax Filing 2025 Return",
            "text": "Alex and Sam filed 2025 federal and state tax returns with CPA Linda Wu on 2026-03-29. Federal refund was $1,120.",
        },
        {
            "title": "Washing Machine Warranty",
            "text": "Bought LG front-load washer WM4000HWA from Costco on 2024-02-18 ($849) with 2-year Costco warranty plus 3-year Allstate protection.",
        },
        {
            "title": "TV Purchase Living Room",
            "text": "Purchased LG C4 65-inch OLED TV on 2025-11-28 Black Friday sale at Best Buy ($1,399).",
        },
        {
            "title": "Passport Renewal Sam",
            "text": "Sam renewed her U.S. passport on 2024-10-14. New passport expires October 2034. Stored in fireproof home safe.",
        },
        {
            "title": "Passport Check Alex",
            "text": "Checked Alex's passport on 2025-01-12—valid until March 2031. Kept in the fireproof safe next to marriage certificate.",
        },
        {
            "title": "Credit Freeze Note",
            "text": "Verified credit freezes remain active for both Alex and Sam at Equifax, Experian, and TransUnion on 2026-01-10.",
        },
        # --- Travel, Family, Food & Misc ---
        {
            "title": "Colorado Trip Summer 2025",
            "text": "Alex and Sam visited Estes Park and Rocky Mountain National Park from 2025-07-24 to 2025-07-29. Stayed at Pine Haven Cabins (#14) and loved hiking Emerald Lake.",
        },
        {
            "title": "Chicago Weekend 2026",
            "text": "Weekend trip to Chicago with Nushi from 2026-06-12 to 2026-06-14. Ate dinner at Girl & the Goat and visited the Art Institute.",
        },
        {
            "title": "India Family Visit Planning",
            "text": "Started checking flights for visiting Sam's family in Bangalore in December 2027. Qatar Airways had the smoothest layover.",
        },
        {
            "title": "Anniversary Dinner 2026",
            "text": "Celebrated Alex and Sam's anniversary on 2026-09-18 at Osteria Bella downtown. Ordered truffle gnocchi and tiramisu.",
        },
        {
            "title": "Sam Birthday 2026",
            "text": "Celebrated Nushi's birthday on 2026-08-11 with a backyard dinner and mango mousse cake from Sweet Crumb Bakery.",
        },
        {
            "title": "Alex Birthday 2026",
            "text": "Celebrated Alex's birthday on 2026-04-19 at Taproom Kitchen with friends; Sam gifted a new espresso grinder (Baratza Encore ESP).",
        },
        {
            "title": "Favorite Coffee Beans",
            "text": "Alex and Sam's favorite espresso beans: Counter Culture Big Trouble medium roast (grind setting 15 on Baratza Encore ESP).",
        },
        {
            "title": "Chai Spice Blend Note",
            "text": "Sam's masala chai ratio: 4 crushed green cardamom pods, 1-inch grated ginger, 2 cloves, pinch of cinnamon, 2 tsp Assam loose leaf, simmer 4 min with whole milk.",
        },
        {
            "title": "Neighbor Contact Info",
            "text": "Next-door neighbors Dave and Sarah Miller (house #412) have our spare house key in case of emergencies while we travel.",
        },
        {
            "title": "Lawn Mower Oil Change",
            "text": "Changed Honda HRX217 lawn mower oil (10W-30) and sharpened blade on 2026-04-11.",
        },
        {
            "title": "Snowblower Pre-Season Check",
            "text": "Replaced shear pins and added fresh ethanol-free fuel with Sta-Bil to the Ariens snowblower on 2026-11-08.",
        },
        {
            "title": "Emergency Plumber Contact",
            "text": "Saved recommendation from neighbor Dave: BlueLine Plumbing (Mike Turner, 555-0194) for reliable non-chain residential plumbing.",
        },
        {
            "title": "Gift Idea for Sam",
            "text": "Note from 2026-10-20: Nushii mentioned really liking the ceramic pour-over dripper at Kinto in matte cream.",
        },
        {
            "title": "Garden Tomato Varieties 2026",
            "text": "Planted Sungold cherry tomatoes, Roma tomatoes, and Thai basil in the raised bed on 2026-05-16. Sungolds produced nonstop through September.",
        },
        {
            "title": "Bike Tune-Up Spring 2026",
            "text": "Took both Trek hybrid bikes to CycleWorks for spring brake adjustment and chain lube on 2026-04-25 ($95 total).",
        },
    ]

    assert len(notes) == 90, f"Expected 90 notes, got {len(notes)}"

    # --- 10 File Uploads (5 PDFs + 5 text/eml files -> Garage S3 + pypdf!) ---
    files: list[dict[str, Any]] = [
        # KEY GROUND-TRUTH PDF: Alex's MOST RECENT completed doctor visit (no word "doctor" in title!)
        {
            "filename": "oakwood_avs_brett_2026_08_22.pdf",
            "content_type": "application/pdf",
            "data": make_simple_pdf([
                "OAKWOOD PRIMARY CARE - AFTER VISIT SUMMARY",
                "Patient: Alex Demo (DOB: 04/19/1990)",
                "Visit Date: August 22, 2026",
                "Attending Provider: Dr. Priya Patel, MD",
                "Visit Type: Annual Preventive Wellness Physical",
                "Vitals: BP 118/76 mmHg, Pulse 64 bpm, Temp 98.4 F",
                "Labs: Comprehensive Metabolic Panel & Lipid Panel normal (LDL 94 mg/dL, A1C 5.2%)",
                "Immunizations: Seasonal Influenza Vaccine administered in left deltoid",
                "Plan: Continue regular exercise. Routine follow-up in 12 months.",
            ]),
        },
        # KEY GROUND-TRUTH PDF: 2026 Subaru brake service ($540.00)
        {
            "filename": "precision_auto_invoice_2026_05_14.pdf",
            "content_type": "application/pdf",
            "data": make_simple_pdf([
                "PRECISION AUTO REPAIR - INVOICE #88412",
                "Customer: Alex Demo",
                "Service Date: May 14, 2026",
                "Vehicle: 2022 Subaru Outback (Mileage: 50,420)",
                "Work Performed: Replace front ceramic brake pads and both front rotors",
                "Parts: $310.00 | Labor: $230.00",
                "TOTAL PAID: $540.00 (Visa ending 4421)",
                "Warranty: 24 months / 24,000 miles on parts and labor.",
            ]),
        },
        {
            "filename": "paws_claws_invoice_maple_2025_05_19.pdf",
            "content_type": "application/pdf",
            "data": make_simple_pdf([
                "PAWS AND CLAWS VETERINARY CLINIC",
                "Patient: Buddy Demo (Canine)",
                "Date: May 19, 2025 | Veterinarian: Dr. Elena Ortiz, DVM",
                "Services: 3-Year Rabies Vaccination (Expires May 19, 2028) - $68.00",
                "Services: Bordetella Intranasal Booster - $40.00",
                "Services: Wellness Exam - $40.00",
                "Total Paid: $148.00",
            ]),
        },
        {
            "filename": "bosch_dishwasher_warranty_2024.pdf",
            "content_type": "application/pdf",
            "data": make_simple_pdf([
                "APPLIANCE RECEIPT & WARRANTY REGISTRATION",
                "Item: Bosch 800 Series Dishwasher SHP78CM5N",
                "Purchase Date: January 14, 2024 | Retailer: Best Buy",
                "Serial Number: FD0401009982",
                "Total Paid: $1,249.00",
                "Warranty: 1-year full manufacturer warranty, 5-year electronics & racks.",
            ]),
        },
        {
            "filename": "summit_roofing_receipt_2025_04_22.pdf",
            "content_type": "application/pdf",
            "data": make_simple_pdf([
                "SUMMIT ROOFING & EXTERIORS - RECEIPT",
                "Date: April 22, 2025 | Homeowners: Alex & Sam Demo",
                "Inspection Findings: Shingles overall in good shape (est. 12+ years remaining).",
                "Repairs: Resecured 3 ridge cap shingles and re-caulked 2 plumbing vent boots.",
                "Amount Paid: $275.00",
            ]),
        },
        {
            "filename": "flight_confirmation_chicago_2026.eml",
            "content_type": "message/rfc822",
            "data": (
                "From: confirmations@united.example\n"
                "To: alex@example.com\n"
                "Date: Tue, 05 May 2026 14:22:00 -0500\n"
                "Subject: Flight Confirmation - Chicago Weekend (June 12-14, 2026)\n\n"
                "Confirmation Code: UAL994K\n"
                "Passengers: Alex Demo, Sam Demo\n"
                "Outbound: June 12, 2026 08:15 AM -> ORD\n"
                "Return: June 14, 2026 06:40 PM <- ORD\n"
                "Total Charged: $486.00\n"
            ).encode("utf-8"),
        },
        {
            "filename": "dentist_reminder_anusha_2026.eml",
            "content_type": "message/rfc822",
            "data": (
                "From: reminders@brightsmile.example\n"
                "To: sam@example.com\n"
                "Date: Mon, 16 Mar 2026 09:00:00 -0500\n"
                "Subject: Appointment Confirmation - BrightSmile Dental\n\n"
                "Hi Sam, this confirms your routine dental cleaning with Dr. Morales\n"
                "on Thursday, March 19, 2026 at 10:30 AM.\n"
            ).encode("utf-8"),
        },
        {
            "filename": "wifi_and_homelab_notes.txt",
            "content_type": "text/plain",
            "data": (
                "Home Network Quick Reference (Updated 2026-10-05)\n"
                "Router: UniFi Dream Machine Pro (192.0.2.30)\n"
                "Main WiFi SSID: KrakenHome\n"
                "Guest WiFi SSID: KrakenGuest (VLAN 40, isolated)\n"
                "Proxmox Host: 192.0.2.30\n"
                "K3s Control Plane: 192.0.2.10\n"
                "NAS NAS: 192.0.2.20\n"
            ).encode("utf-8"),
        },
        {
            "filename": "emergency_contacts_2026.txt",
            "content_type": "text/plain",
            "data": (
                "Household Emergency Contacts (Reviewed 2026-07-01)\n"
                "24/7 Emergency Vet: Metro Animal ER - 555-0148 (15 min away on Oak Ave)\n"
                "Primary Vet: Paws & Claws Vet Clinic (Dr. Elena Ortiz) - 555-0122\n"
                "HVAC Service: Apex HVAC - 555-0177\n"
                "Spare Key Holders: Dave & Sarah Miller (#412 next door)\n"
            ).encode("utf-8"),
        },
        {
            "filename": "chewy_order_receipt_2026_09.txt",
            "content_type": "text/plain",
            "data": (
                "Chewy Autoship Receipt - Order #CHW-904412\n"
                "Order Date: September 15, 2026\n"
                "Items:\n"
                "- Purina Pro Plan Sensitive Skin & Stomach Salmon 30 lb bag: $72.48\n"
                "- Greenies Original Dental Treats (Regular): $31.99\n"
                "Total Charged: $104.47\n"
            ).encode("utf-8"),
        },
    ]

    assert len(files) == 10, f"Expected 10 files, got {len(files)}"
    return notes, files


@dataclass
class EvalCase:
    name: str
    question: str
    must_contain_any: list[list[str]]  # Each inner list is an OR-group; ALL groups must match
    must_not_contain: list[str]


EVAL_CASES: list[EvalCase] = [
    EvalCase(
        name="1. Alex's most recent doctor visit (temporal + trap resistance)",
        question="When was the last time Alex went to the doctor?",
        must_contain_any=[
            ["august 22, 2026", "aug 22, 2026", "2026-08-22"],
            ["patel", "oakwood"],
        ],
        must_not_contain=[],
    ),
    EvalCase(
        name="2. Exact medication recall (keyword + alias 'your-org')",
        question="What antibiotic was Alex prescribed for his sinus infection?",
        must_contain_any=[
            ["amoxicillin"],
            ["500", "kim", "2025"],
        ],
        must_not_contain=[],
    ),
    EvalCase(
        name="3. Pet alias ('Mapley') + rabies vaccine date & expiration",
        question="When did Buddy last get her rabies vaccine and when does it expire?",
        must_contain_any=[
            ["may 19, 2025", "2025-05-19"],
            ["2028"],
        ],
        must_not_contain=[],
    ),
    EvalCase(
        name="4. Needle-in-haystack house fact (furnace filter size)",
        question="What size furnace filter do we buy?",
        must_contain_any=[
            ["16x25x4"],
            ["merv 11"],
        ],
        must_not_contain=[],
    ),
    EvalCase(
        name="5. Needle-in-haystack house fact (living room paint)",
        question="What paint color did we use in the living room?",
        must_contain_any=[
            ["alabaster"],
            ["7008", "sherwin"],
        ],
        must_not_contain=[],
    ),
    EvalCase(
        name="6. Multi-record 2026 car maintenance aggregation (3 records = $740)",
        question="What car maintenance did we do on the Subaru in 2026 and how much did it cost in total?",
        must_contain_any=[
            ["112.50"],
            ["540"],
            ["87.50"],
            ["740"],
        ],
        must_not_contain=[],
    ),
    EvalCase(
        name="7. Negative control / anti-hallucination (Veer teeth cleaning)",
        question="When did Veer last have his teeth cleaned?",
        must_contain_any=[
            ["no record", "not found", "don't have", "do not have", "couldn't find", "could not find", "no mention", "no information", "no records"],
        ],
        must_not_contain=[],
    ),
    EvalCase(
        name="8. Sam's most recent doctor visit (alias 'Nushi')",
        question="When was the last time Sam went to the doctor?",
        must_contain_any=[
            ["november 12, 2026", "nov 12, 2026", "2026-11-12"],
            ["park", "summit"],
        ],
        must_not_contain=[],
    ),
]


def ingest_all(base_url: str, host: str, workers: int) -> dict[str, Any]:
    notes, files = build_dataset()
    headers = {"Host": host}

    latencies: list[float] = []
    errors: list[str] = []
    stats = {
        "notes_ok": 0,
        "files_ok": 0,
        "deduplicated": 0,
        "chunks_created": 0,
        "events_created": 0,
        "s3_uploads": 0,
    }

    def _send_note(idx_note: tuple[int, dict[str, Any]]) -> tuple[str, float, dict[str, Any]]:
        idx, item = idx_note
        t0 = time.perf_counter()
        with httpx.Client(timeout=90.0) as client:
            r = client.post(
                f"{base_url}/ingest/note",
                headers=headers,
                json={
                    "title": item["title"],
                    "text": item["text"],
                    "tags": [BENCHMARK_TAG],
                    "ingested_by": "benchmark_100",
                },
            )
            r.raise_for_status()
            return f"note#{idx+1}", time.perf_counter() - t0, r.json()

    def _send_file(idx_file: tuple[int, dict[str, Any]]) -> tuple[str, float, dict[str, Any]]:
        idx, item = idx_file
        t0 = time.perf_counter()
        with httpx.Client(timeout=90.0) as client:
            r = client.post(
                f"{base_url}/ingest/file",
                headers=headers,
                files={"file": (item["filename"], item["data"], item["content_type"])},
                data={"ingested_by": "benchmark_100"},
            )
            r.raise_for_status()
            return f"file#{idx+1}:{item['filename']}", time.perf_counter() - t0, r.json()

    t_start = time.perf_counter()
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(_send_note, pair) for pair in enumerate(notes)]
        futures += [pool.submit(_send_file, pair) for pair in enumerate(files)]

        completed = 0
        for fut in concurrent.futures.as_completed(futures):
            completed += 1
            try:
                label, dt, data = fut.result()
                latencies.append(dt)
                if label.startswith("note#"):
                    stats["notes_ok"] += 1
                else:
                    stats["files_ok"] += 1
                if data.get("deduplicated"):
                    stats["deduplicated"] += 1
                stats["chunks_created"] += int(data.get("chunks_created", 0))
                stats["events_created"] += int(data.get("events_created", 0))
                if data.get("s3_key"):
                    stats["s3_uploads"] += 1
                if completed % 20 == 0 or completed == len(futures):
                    print(
                        f"  [{completed:3d}/{len(futures)}] elapsed={time.perf_counter()-t_start:.1f}s "
                        f"last={label} ({dt:.2f}s) events_total={stats['events_created']}"
                    )
            except Exception as exc:
                errors.append(str(exc))
                print(f"  [ERR] {exc}")

    total_time = time.perf_counter() - t_start
    return {
        **stats,
        "total_items": len(notes) + len(files),
        "errors": errors,
        "wall_seconds": round(total_time, 2),
        "p50_sec": round(statistics.median(latencies), 2) if latencies else None,
        "p95_sec": round(sorted(latencies)[int(0.95 * (len(latencies) - 1))], 2) if latencies else None,
    }


def run_evals(base_url: str, host: str) -> tuple[int, int]:
    headers = {"Host": host}
    passed = 0
    print("\n=== RUNNING 8 RAG EVALUATION QUERIES ===")
    with httpx.Client(timeout=120.0) as client:
        for case in EVAL_CASES:
            t0 = time.perf_counter()
            r = client.post(
                f"{base_url}/ask",
                headers=headers,
                json={"question": case.question},
            )
            dt = time.perf_counter() - t0
            if r.status_code != 200:
                print(f"\n[FAIL] {case.name} ({dt:.2f}s) -> HTTP {r.status_code}: {r.text}")
                continue
            body = r.json()
            answer = body.get("answer", "")
            lower = answer.lower()
            tools = body.get("tool_calls_used", [])

            missing_groups = [
                group for group in case.must_contain_any if not any(tok in lower for tok in group)
            ]
            forbidden_hits = [tok for tok in case.must_not_contain if tok in lower]
            ok = not missing_groups and not forbidden_hits
            if ok:
                passed += 1

            status = "PASS" if ok else "FAIL"
            print(f"\n[{status}] {case.name} ({dt:.2f}s)")
            print(f"  Q: {case.question}")
            print(f"  Tools ({len(tools)}): {' | '.join(tools)}")
            print(f"  A: {answer}")
            if missing_groups:
                print(f"  Missing expected tokens: {missing_groups}")
            if forbidden_hits:
                print(f"  Forbidden tokens matched: {forbidden_hits}")

    print(f"\n=== SCORE: {passed}/{len(EVAL_CASES)} PASSED ===")
    return passed, len(EVAL_CASES)


def main() -> None:
    parser = argparse.ArgumentParser(description="100-item Family Brain RAG benchmark")
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL)
    parser.add_argument("--host", default=DEFAULT_HOST_HEADER)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--eval-only", action="store_true")
    args = parser.parse_args()

    print(f"Target: {args.base_url} (Host: {args.host})")
    if not args.eval_only:
        print("=== INGESTING 100 ITEMS (90 notes + 10 PDF/text/eml files) ===")
        summary = ingest_all(args.base_url, args.host, args.workers)
        print("\n=== INGEST SUMMARY ===")
        for k, v in summary.items():
            print(f"  {k}: {v}")

    run_evals(args.base_url, args.host)


if __name__ == "__main__":
    main()
