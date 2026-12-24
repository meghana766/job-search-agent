"""
Phase 2 - Title + experience filter (rules only, no LLM).

Reads the India jobs collected in jobs.db and classifies each against the
brief into: core / ai_native / product / adjacent, dropping rejects.
(product = plain Product Manager / Owner / Program Manager with no AI or tech
 angle: listed below your AI ops / solutions / business execution focus.)
(core = your target roles, focus first: AI operations / enablement, AI solutions /
 deployment, business execution / strategy & ops, automation, business systems;
 then technical / digital / platform / AI / automation product and program roles.)

Experience (experience.py): a job whose REQUIRED minimum is 5+ years is rejected;
preferred years never reject. A Senior / Sr / Lead / Principal / Staff / Group title
is not rejected for its title. Each job's assessment is stored in jobs.db (table
experience) and in experience_decisions.jsonl.
Writes shortlist.csv and prints the grouped shortlist.

Run:  python filter_jobs.py
"""

import sqlite3, re, sys, csv, json
from datetime import datetime, timezone, timedelta
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

from collect import BLOCKLIST      # recruiters / test boards, never shortlisted
import experience

BASE      = Path(__file__).resolve().parent
DB        = BASE / "jobs.db"
EXPORT    = BASE / "shortlist.csv"
DECISIONS = BASE / "experience_decisions.jsonl"   # why each job passed or failed on experience
LAST_DAYS = 2

# ----- location rules (from the brief) --------------------------------------
# First choice also includes remote India and jobs that only say "Karnataka".
LOC_P1       = {"Bengaluru", "Pune", "Mumbai", "Hyderabad", "Chennai",
                "Belgium", "Austria"}   # first choice (+ remote India); Belgium / Austria added too
LOC_P2       = {"Gurugram", "Noida"}                           # also fine
LOC_REJECT   = {"Kolkata", "Ahmedabad"}                        # not wanted
LOC_REVIEW   = {"Delhi"}                                       # not listed -> review

# ----- experience rule ------------------------------------------------------
# Years are read from the description AND the title by experience.py.
#   a REQUIRED minimum of 5+ years -> rejected ("5+", "5-7", "minimum 5 years in X")
#   4 years -> kept, marked "4y (stretch)"; 3-5 years -> minimum 3 -> kept
#   "preferred" years never reject; no years -> kept ("exp unknown" if there was no description)
# The old extra rule (senior-type titles rejected at 4+ years) is gone: 4 years is eligible
# for every title. SENIOR_REJECT_AT_YEARS stays as a name for old imports.
REJECT_AT_YEARS        = experience.REJECT_AT_YEARS
SENIOR_REJECT_AT_YEARS = REJECT_AT_YEARS

# ----- title rules ----------------------------------------------------------
# Director / VP / Chief / Head of: rejected by title alone.
HARD_SENIOR = re.compile(r'\b(director|vice\s*president|vp|svp|evp|chief|cxo|head\s+of|president)\b', re.I)
# Senior-type words: NOT rejected by title. The description is read instead and
# the job is rejected if it asks for SENIOR_REJECT_AT_YEARS or more.
SOFT_SENIOR = re.compile(r'\b(senior|sr\.?|lead|principal|staff|group)\b', re.I)

def is_senior(title):
    return bool(SOFT_SENIOR.search(title or ""))

# AI-native "unusual" roles (JumpCloud / Prodigal / Zeta type)
AI_WORD   = re.compile(r'\b(ai|gen\s*ai|genai|llms?|agents?|agentic|automations?|forward[-\s]deployed|deployment)\b', re.I)
AI_SHAPE  = re.compile(r'\b(ops|operations|deployment|forward[-\s]deployed|specialist|solutions|enablement|application operations)\b', re.I)

CORE = re.compile(r'(product\s+manager|product\s+owner|product\s+builder|product\s+management|product\s+lead\b|technical\s+product|associate\s+product|product\s+operations|product\s+strateg|product\s+specialist|product\s+experience|product\s+ops)', re.I)
# Of those, the ops / specialist / technical kind stay core; a plain Product Manager /
# Owner / Lead with no AI or tech angle goes to the lower "product" group.
CORE_KEEP = re.compile(r'(product\s+builder|technical\s+product|product\s+operations|product\s+ops|product\s+specialist'
                       r'|product\s+experience|product\s+strateg)', re.I)
# Also core: plain Program Manager (no qualifier) and the business-systems /
# enterprise roles (your list 5).
CORE_PROGRAM = re.compile(r'program(?:me)?s?\s+(?:manag|lead\b)', re.I)
_ENT = r'(?:enterprise\s+applications?|enterprise\s+platforms?|business\s+systems|business\s+technology|digital\s+solutions)'
CORE_ENTERPRISE = re.compile(rf'\b{_ENT}\s+manager\b|\bmanager\b[\s,\-–—:|(]+(?:of\s+)?{_ENT}\b', re.I)
ADJ  = re.compile(r'(product\s+analyst|product\s+analytics|business\s+analyst|technical\s+program|revenue\s+operations|revops|sales\s+operations|gtm\s+operations|strategy\s+(and|&)\s+operations|business\s+operations)', re.I)

# ----- target titles (your lists) - all go to core --------------------------
# These are checked first, so they reach core even when the title also has a
# word that would otherwise exclude it (e.g. "Engineering Program Manager").
# A title is a target when it is:
#   1) any Product Owner, Technical Program Manager, or TPM
#   2) a Program Manager with a PROGRAM_QUAL word anywhere in the title, e.g.
#      "IT Program Manager", "Program Manager - Digital", "GenAI Program Manager"
#   3) a Product Manager / Product Lead with a PRODUCT_QUAL word anywhere, e.g.
#      "Platform Product Manager", "Product Lead - Technology", "AI Product Manager"
#   4) an AI / automation / transformation manager or lead (your list 4), e.g.
#      "Digital Transformation Manager", "Intelligent Automation Manager",
#      "AI Adoption Manager", "Manager - Business Transformation"
PRIORITY = re.compile(r'(product\s+owner|product\s+builder|technical\s+program(?:me)?s?\s+manag|\btpm\b)', re.I)

# AI / automation / research words: count for program AND product titles
QUAL_AI = (r'\bai\b|\bgen\s*ai\b|generative\s+ai|artificial\s+intelligence|\bllms?\b'
           r'|\bml\b|machine\s+learning|agentic|automat|\brpa\b|\bresearch\b')
PROGRAM_ROLE = re.compile(r'program(?:me)?s?\s+(?:manag|lead\b)', re.I)
PROGRAM_QUAL = re.compile(r'(' + QUAL_AI + r'|\btechnical\b|\btechnology\b|\bdigital\b|(?-i:\bIT\b)'
                          r'|\bengineering\b|\bplatforms?\b|\btransformation\b)', re.I)
PRODUCT_ROLE = re.compile(r'product\s+manag|product\s+lead\b', re.I)
PRODUCT_QUAL = re.compile(r'(' + QUAL_AI + r'|\btechnical\b|\btechnology\b|\bplatforms?\b'
                          r'|\benterprise\b|\bdigital\b|\bapis?\b)', re.I)

# list 4: <qualifier> <transformation|automation|adoption> <manager|lead>, either order.
# "IT" only counts in capitals, so the word "it" never matches.
_CHG_Q = r'(?:ai|gen\s*ai|genai|digital|business|technology|process|intelligent|(?-i:IT))'
_CHG_N = r'(?:transformation|automation|adoption)'
CHANGE_ROLE = re.compile(rf'\b{_CHG_Q}\s+{_CHG_N}\s+(?:manager|lead)\b'
                         rf'|\b(?:manager|lead)\b[\s,\-–—:|(]+(?:of\s+)?{_CHG_Q}\s+{_CHG_N}\b', re.I)
# ...but never QA / test automation or engineering jobs
NOT_CHANGE = re.compile(r'\b(test|testing|qa|tester|sdet|engineer|developer)\b', re.I)

# ----- top combinations -----------------------------------------------------
# technical / RPA / AI / agentic / automation  +  product or program
# +  manager / owner / lead, in ANY order:
#   "Technical Product Owner", "Program Manager - RPA", "Manager, AI Product",
#   "Product Automation Manager", "Owner - Product (Agentic AI)"
# These are core and are listed first. To add a word, extend _TOP_Q.
_TOP_Q  = (r'(?:technical|rpa|robotic\s+process\s+automation|ai|gen\s*ai|generative\s+ai'
           r'|artificial\s+intelligence|agentic|agents?|automations?|automated)')
_TOP_P  = r'(?:products?|program(?:me)?s?)'
# "Product Builder" has no manager/owner word, so it is matched on its own in is_top
# ...and also with words in between or reversed: "Product AI Builder", "Product & Growth
# Builder", "AI Product Builder", "Builder, Product (AI)", "Builder - Product Strategy".
_PB_GAP = r'(?:[\s,/&()|:–—-]+[\w.+]+){0,3}?[\s,/&()|:–—-]+'
TOP_BUILDER = re.compile(r'\bproduct' + _PB_GAP + r'builders?\b|\bbuilders?' + _PB_GAP + r'product\b', re.I)
BUILDER_NOT = re.compile(r'\b(marketing|sales|recruit\w*|talent|hr|brand|community|team\s+builder|pipeline)\b', re.I)
_TOP_M  = r'(?:manager|management|owner|lead)'
_GAP    = r'[\s,\-–—:|(/&)]+(?:of\s+|and\s+)?'
TOP_QUAL = re.compile(rf'\b{_TOP_Q}\b', re.I)
TOP_ROLE = re.compile(
    # product [AI] manager
    rf'\b{_TOP_P}{_GAP}(?:{_TOP_Q}{_GAP})*{_TOP_M}\b'
    # manager, [AI] product - the words before "manager" may only be a level
    # (so not "Engineering Manager, AI Product"), and nothing but a qualifier
    # may follow "product" (so not "Manager, AI Product Marketing")
    rf'|^\W*(?:(?:senior|sr\.?|group|principal|staff|associate|assistant|deputy)\s+)*'
    rf'(?:manager|owner|lead){_GAP}(?:{_TOP_Q}{_GAP})*{_TOP_P}\b'
    rf'(?=\s*$|\s*[,\-–—:|(/)]|\s+(?:{_TOP_Q}|management|operations|ops)\b)', re.I)

def is_top(title):
    t = title or ""
    return bool((TOP_BUILDER.search(t) and not BUILDER_NOT.search(t))
                or (TOP_QUAL.search(t) and TOP_ROLE.search(t)))

# ----- software engineering jobs --------------------------------------------
# Rejected even when the title also says "product operations" etc. A product /
# program manager or owner whose AREA is engineering is kept ("Product Manager -
# Platform Engineering"); real Product Operations jobs are not affected.
SWE_START = re.compile(r'^\W*(?:(?:senior|sr\.?|junior|jr\.?|lead|principal|staff|associate)\s+)*'
                       r'(?:software|backend|back[-\s]end|front[-\s]?end|full[-\s]?stack)\s+'
                       r'(?:development\s+)?(?:engineer|developer)', re.I)
SWE_WORD  = re.compile(r'\b(engineers?|developers?|sde|swe|sdet|programmers?)\b', re.I)
PM_ROLE   = re.compile(r'\b(?:products?|program(?:me)?s?)\s+(?:manager|owner|lead)\b', re.I)

def is_swe(title):
    t = title or ""
    return bool(SWE_START.search(t)
                or (SWE_WORD.search(t) and not PM_ROLE.search(t) and not is_top(t)))

# Operations Manager / Lead, but only the product-, AI- or tech-flavoured kind.
# Admin-type operations (HR, facilities, field, warehouse, finance, legal,
# marketing, compliance, KYC/AML, support desks) are left out.
OPS_ROLE = re.compile(r'operations?\s+(?:manager|lead)\b'
                      # "Manager, Platform Operations" / "Lead - Product Operations (AI)": a few words may sit between
                      r'|\b(?:manager|lead)\b[\s,\-–—:|(]+(?:of\s+)?(?:[\w&/]+[\s,\-–—:|(]+){0,3}?operations?\b', re.I)
OPS_QUAL = re.compile(r'(' + QUAL_AI + r'|\bproduct\b|\bplatforms?\b|\btechnology\b|\btech\b|\btechnical\b'
                      r'|\bdigital\b|\btransformation\b|\bsystems?\b|\bprocess\b|\bgrowth\b'
                      r'|\bpayments?\b|\bpartner\b|\brevenue\b|\bbusiness\b|\bstrategy\b|\bimplementation\b)', re.I)
# fintech / SaaS operations titles that need no qualifier of their own
OPS_EXTRA = re.compile(r'strategy\s*(?:&|and)\s*operations|\bpartner\s+operations|\bpayments?\s+(?:operations|process)'
                       r'|implementation\s*(?:&|and)\s*partner|\b(?:api|edi)\s+operations|\bai\s+enablement'
                       r'|\bai\s+workflow|\b(?:revenue|business)\s+operations\s+(?:manager|lead)', re.I)
OPS_NOT  = re.compile(r'\b(hr|human|people|admin\w*|facilit\w*|office|field|warehouse|hubs?|logistics|supply|fleet'
                      r'|finance|financial|accounts?|payroll|legal|marketing|compliance|kyc|aml|edd|fraud|fincrime'
                      r'|retail|store|branch|clinic\w*|hospital|restaurant|plant|manufacturing|call\s+cent\w+|bpo'
                      r'|customer\s+support|voice(?:\s+process)?|monitoring|associate)\b', re.I)

def is_ops_target(title):
    t = title or ""
    if OPS_NOT.search(t):
        return False
    return bool(OPS_EXTRA.search(t) or (OPS_ROLE.search(t) and OPS_QUAL.search(t)))

# Strategy & operations / business management / transformation / strategic
# programmes (the second career track). Always core.
STRAT_ROLE = re.compile(r"""
    strateg(?:y|ic)\s*(?:&|and|/)\s*(?:business\s+)?operations
  | strategic\s+(?:operations|initiatives?|programmes?|programs?)
  | strategy\s+execution
  | business\s+strategy
  | corporate\s+(?:strategy|development|planning)
  | strategy\s+(?:analyst|associate|manager|consultant|lead|and\s+planning|&\s+planning)
  | strategic\s+planning
  | business\s+(?:operations?|management|execution|performance)\s+(?:analyst|associate|manager|consultant|partner)
  | business\s+management\b
  | \bcoo\b | office\s+of\s+(?:the\s+)?coo
  | founder['’]?s?\s+office
  | product\s+(?:enablement|delivery\s+analyst|governance|strategy)
  | (?:business|operations?|operational|digital|process|risk|finance|technology|lending|credit|mortgage)\s+transformation
  | transformation\s+programmes?
  | (?:business\s+)?process\s+(?:improvement|excellence)
  | operational\s+excellence
  | programmes?\s+management\s+(?:analyst|associate|office)
  | (?:business|product|strategic|technical)\s+programmes?\s+(?:manager|associate|analyst|lead)
  | financial\s+business\s+management
  | business\s+execution
  | \bai\s+(?:operations|enablement)
  | revenue\s+operations\s+(?:analyst|associate|manager)
""", re.I | re.X)
STRAT_NOT = re.compile(r'\b(hr|human\s+resources|facilit\w*|warehouse|supply\s+chain|logistics|customer\s+support'
                       r'|call\s+cent\w+|kyc|aml|payroll|sales|recruit\w*|marketing|admin\w*'
                       # credit / lending / loans are allowed: the candidate's fintech (mortgage) work
                       # ... but credit-risk strategy (portfolio risk analytics) is not
                       r'|credit\s+(?:risk|strategy)|risk\s+strategy|collections?|fraud|actuar\w*|treasury)\b', re.I)

def is_strat_target(title):
    t = title or ""
    return bool(STRAT_ROLE.search(t) and not STRAT_NOT.search(t) and not NOT_CHANGE.search(t))

# "AI Automation Specialist" and kin: an AI / intelligent / agentic / workflow automation
# specialist, analyst, consultant... Never test, marketing, sales or engineering automation.
AI_AUTO = re.compile(r'\b(?:ai|gen\s*ai|genai|generative\s+ai|intelligent|agentic|llm|workflow|process|business|rpa)\s*'
                     r'(?:and\s+|&\s*|/\s*)?(?:ai\s+)?automations?\s+(?:specialist|analyst|associate|consultant|lead|manager|expert|strategist|architect|owner)\b'
                     r'|\bautomations?\s+(?:specialist|analyst)\s*[-,(]\s*ai\b|\bai\s+(?:specialist|enablement\s+specialist)\b', re.I)
AI_AUTO_NOT = re.compile(r'\b(test|testing|qa|quality|marketing|sales|seo|email|hr|recruit\w*|payroll|warehouse|plc|scada|industrial|mechanical|robotics|network|devops|infrastructure)\b', re.I)

# AI automation / internal-tools builders, in any wording: "Internal Tools Builder",
# "AI Automation Builder", "AI Workflow Builder", "Agent Builder", "No-Code Specialist",
# "Internal Tools Analyst", "AI Operations Specialist", "AI Implementation Consultant", ...
_GAP = r'(?:[\s,/&()|:–—-]+[\w.+]+){0,2}?[\s,/&()|:–—-]+'
_AIW = (r'(?:ai|gen\s*ai|genai|llm|agent(?:ic|s)?|automations?|workflows?|internal\s+tools?|internal\s+tooling|no[-\s]?code|'
        r'low[-\s]?code|rpa|business\s+automation|process\s+automation|intelligent\s+automation)')
_RLS = r'(?:specialist|analyst|associate|consultant|lead|manager|owner|operator|strategist|expert|partner|architect)'
AI_BUILD = re.compile(
    rf'\b{_AIW}{_GAP}builders?\b|\bbuilders?{_GAP}{_AIW}\b'
    rf'|\binternal\s+(?:tools?|tooling|systems)\s+{_RLS}\b'
    rf'|\b(?:no[-\s]?code|low[-\s]?code)\s+(?:\w+\s+)?{_RLS}\b'
    rf'|\bai\s+(?:operations|ops|implementation|enablement|adoption|workflow)\s+{_RLS}\b'
    rf'|\b(?:workflow|process|business|it|intelligent)\s+automation\s+{_RLS}\b'
    rf'|\bautomation\s+(?:and\s+ai\s+)?{_RLS}\b', re.I)
AI_BUILD_NOT = re.compile(r'\b(test|testing|qa|quality|marketing|sales|seo|email|hr|recruit\w*|talent|payroll|warehouse|plc|scada|'
                          r'industrial|mechanical|robotics|network|devops|infrastructure|engineer\w*|developer|team\s+builder|'
                          r'pipeline|brand|community|website)\b', re.I)

def is_ai_auto(title):
    t = title or ""
    return bool((AI_AUTO.search(t) and not AI_AUTO_NOT.search(t) and not NOT_CHANGE.search(t))
                or (AI_BUILD.search(t) and not AI_BUILD_NOT.search(t)))

def is_target(title):
    t = title or ""
    return bool(PRIORITY.search(t) or is_ops_target(t) or is_strat_target(t) or is_ai_auto(t)
                or (PROGRAM_ROLE.search(t) and PROGRAM_QUAL.search(t))
                or (PRODUCT_ROLE.search(t) and PRODUCT_QUAL.search(t))
                or (CHANGE_ROLE.search(t) and not NOT_CHANGE.search(t)))

# obvious non-product functions (only used when nothing product-ish matched)
EXCLUDE_FUNC = re.compile(r'\b(software|developer|sde|sre|devops|site\s+reliability|data\s+scientist|data\s+analyst|business\s+intelligence|bi\s+analyst|\bqa\b|tester|designer|\bux\b|\bui\b|account\s+executive|sales\b|marketing|recruit|talent|security\s+engineer|network\s+engineer|administrator|financial\s+analyst|accountant|consultant)\b', re.I)

# "AI Solutions Architect" (also "Solutions Architect - AI", "GenAI Solution Architect").
# Not software / cloud / data / network / security / infrastructure architects.
AI_SA = re.compile(r'\b(?:ai|gen\s*ai|genai|generative\s+ai|llm|agentic|machine\s+learning|ml)\b[^|]{0,25}\bsolutions?\s+(?:architect|consultant|specialist|engineer\w*)'
                   r'|\bsolutions?\s+(?:architect|consultant)\b[^|]{0,15}\b(?:ai|gen\s*ai|genai|generative\s+ai|llm|agentic)\b', re.I)
AI_SA_NOT = re.compile(r'\b(software|cloud|data|network|security|infrastructure|devops|sap|erp|storage|sales\s+engineer|pre-?sales)\b', re.I)

# "Deployment Strategist", "AI Deployment Strategist", "Forward Deployed Strategist" (Palantir-style)
DEPLOY = re.compile(r'\b(?:deployment|deployed|implementation)\s+(?:strategists?|strategy\s+(?:lead|manager|associate|analyst))\b'
                    r'|\bforward[\s-]deployed\s+(?:strategist|ai\s+strategist|product\s+(?:manager|strategist))\b', re.I)

def is_ai_solutions(title):
    t = title or ""
    return bool((AI_SA.search(t) and not AI_SA_NOT.search(t)) or (DEPLOY.search(t) and not AI_SA_NOT.search(t)))

# Customer Success Manager / Specialist / Associate / Lead ... (not support or sales)
CS_ROLE = re.compile(r'\bcustomer\s+success\b', re.I)
CS_NOT = re.compile(r'\b(support|helpdesk|help\s+desk|call\s+cent\w+|voice|chat|sales|account\s+executive|collections|renewals?\s+(?:sales|executive)|intern)\b', re.I)

def is_customer_success(title):
    t = title or ""
    return bool(CS_ROLE.search(t) and not CS_NOT.search(t))

# Business-systems / technology-business consulting roles:
# "Senior Technology Business Systems Consultant", "Business Systems Analyst",
# "Technology Business Partner", "Enterprise Systems Consultant".
BIZ_SYS = re.compile(
    r'\b(?:business|enterprise|corporate)\s+systems?\s+(?:consultant|analyst|specialist|manager|lead|partner|owner|associate)\b'
    r'|\b(?:technology|technical|digital|it|enterprise)\s+business\s+(?:systems?\s+)?(?:consultant|analyst|partner|manager|associate|lead)\b'
    r'|\b(?:technology|digital)\s+(?:business\s+)?(?:systems?\s+)?consultant\b', re.I)
BIZ_SYS_NOT = re.compile(r'\b(sales|finance|financial|account(?:s|ing)?|payroll|hr|recruit\w*|support|network|security|'
                         r'infrastructure|engineer\w*|developer|devops|test\w*|qa|intern)\b', re.I)

def is_biz_systems(title):
    t = title or ""
    return bool(BIZ_SYS.search(t) and not BIZ_SYS_NOT.search(t))

# Consultant roles she wants (24 Dec 2026): technical / solution / implementation,
# AI / GenAI, and platform consultants (SAP, Salesforce, ServiceNow, Workday,
# Oracle, D365, Power Platform ...). "Consultant" must be the role word; a company
# name such as "Tieto Tech Consulting" does not count. A plain "Consultant" with no
# qualifier is not taken by title (its description can still rescue it).
CONSULT_ROLE = re.compile(r'\bconsultants?\b', re.I)
CONSULT_TECH = re.compile(r'\b(?:technical|techno[\s-]*functional|functional|technology|tech|solutions?|implementation'
                          r'|integration|digital|automation|process|platform|cloud|data|analytics|erp|crm|hcm|scm'
                          r'|presales|pre[\s-]sales)\b', re.I)
CONSULT_AI   = re.compile(r'\b(?:ai|gen\s*ai|genai|generative\s+ai|llms?|agentic|machine\s+learning|ml\s*ops|mlops|ml'
                          r'|copilot|intelligent\s+automation|rpa)\b', re.I)
CONSULT_PLATFORM = re.compile(r'\b(?:sap|s/4\s*hana|s4\s*hana|salesforce|sfdc|servicenow|workday|oracle|netsuite|d365'
                              r'|dynamics(?:\s+365)?|power\s*(?:platform|apps|automate|bi)|hubspot|zendesk|snowflake'
                              r'|databricks|celonis|pega|appian|uipath|blue\s*prism|automation\s+anywhere|coupa|ariba'
                              r'|successfactors|veeva|guidewire|murex|temenos|finacle|calypso)\b', re.I)
CONSULT_NOT  = re.compile(r'\b(sales|marketing|tax|audit\w*|accounting|accountant|recruit\w*|staffing|talent|legal'
                          r'|cyber|security|network\w*|infrastructure|support|help\s*desk|service\s+desk|clinical|medical|nurs\w*|insurance\s+sales'
                          r'|real\s+estate|travel|beauty|fitness|wellness|interior|fashion|retail\s+store'
                          r'|engineers?|developers?|sde|programmers?)\b', re.I)

def consultant_kind(title):
    """'ai' / 'platform' / 'technical' for a wanted consultant title, else ''."""
    t = title or ""
    if not CONSULT_ROLE.search(t) or CONSULT_NOT.search(t):
        return ""
    if CONSULT_AI.search(t):
        return "ai"
    if CONSULT_PLATFORM.search(t):
        return "platform"
    if CONSULT_TECH.search(t):
        return "technical"
    return ""

# Keyword families (all equal priority): AgentOps / AI operations / enablement / implementation /
# integration, intelligent + workflow + business-process automation, business systems / technology,
# enterprise applications / solutions / workflow / AI, systems integration, internal tools,
# business / technology / digital transformation, process excellence, solutions implementation,
# forward deployed, technical solutions / operations, solutions consulting, business operations,
# strategy execution, AI governance / evaluation, technical programme management,
# analytics operations, decision intelligence. Needs a non-engineering role word.
FAMILY_PHRASE = re.compile(
    r'\bagent[\s-]?ops\b|\bdigital\s+operations\b|\bai\s+(?:operations|ops|enablement|implementation|integration|governance|evaluation|quality|assurance)\b'
    r'|\bagentic\s+ai\b|\bintelligent\s+automation\b|\b(?:workflow|business\s+process|process)\s+automation\b'
    r'|\benterprise\s+(?:ai|applications?|solutions?|workflows?|systems?)\b|\bbusiness\s+(?:systems?|technology|transformation|operations)\b'
    r'|\b(?:systems?|solutions?)\s+(?:integration|implementation)\b|\binternal\s+(?:tools?|tooling)\b'
    r'|\b(?:technology|digital)\s+transformation\b|\bforward[\s-]deployed\b|\btechnical\s+(?:solutions?|operations)\b'
    r'|\bprocess\s+excellence\b|\bsolutions?\s+consulting\b|\bstrategy\s+execution\b|\btechnical\s+programme?s?\s+manage\w*'
    r'|\banalytics\s+operations\b|\bdecision\s+intelligence\b|\bevaluation\s+(?:and|&)\s+quality\b', re.I)
FAMILY_ROLE = re.compile(r'\b(?:manager|specialist|analyst|consultant|lead|owner|partner|associate|strategist|coordinator|'
                         r'program(?:me)?|architect|advisor|administrator)\b', re.I)
FAMILY_NOT = re.compile(r'\b(sales|hr|human\s+resources|recruit\w*|talent|payroll|account(?:s|ing)?|finance|financial|'
                        r'support|helpdesk|help\s+desk|network|security|infrastructure|engineer\w*|developer|devops|'
                        r'test\w*|qa|marketing|intern|warehouse|plc|scada|industrial|mechanical|clinical|legal|'
                        r'cloud|data\s+(?:engineer|scientist)|software|presales|pre-sales|python|java|mlops|sql|'
                        r'jira|administrator)\b', re.I)

def is_family(title):
    t = title or ""
    return bool(FAMILY_PHRASE.search(t) and FAMILY_ROLE.search(t) and not FAMILY_NOT.search(t)
                and not NOT_CHANGE.search(t))

# ----- visa sponsorship -----------------------------------------------------
# Postings that say they will NOT sponsor a visa / need an existing right to work.
_NEG = r"(?:no|not|never|without|cannot|can['’]?t|unable\s+to|won['’]?t|will\s+not|do(?:es)?\s+not|don['’]?t|not\s+able\s+to|not\s+(?:currently\s+)?(?:offer|provide|available))"
NO_SPONSOR = re.compile(
    rf"\b{_NEG}\b[^.;\n]{{0,70}}?\b(?:visa|work\s+permit|immigration|employment)?\s*sponsor\w*"
    rf"|\bsponsorship\b[^.;\n]{{0,30}}\b(?:is\s+)?(?:not|unavailable|n['’]t)\b[^.;\n]{{0,15}}(?:available|offered|provided|possible)?"
    r"|\bauthori[sz]ed\s+to\s+work\b[^.;\n]{0,70}\bwithout\b[^.;\n]{0,25}\bsponsor", re.I)
SPONSOR_OK = re.compile(r"\b(?:will|can|may|do(?:es)?|able\s+to|happy\s+to)\s+(?:provide|offer|support|sponsor)\b[^.;\n]{0,25}\b(?:visa|sponsorship|relocation)|\bvisa\s+sponsorship\s+(?:is\s+)?(?:available|offered|provided)", re.I)

def no_sponsorship(text):
    """Words from the posting saying it will not sponsor a visa (or needs the right to
    work already), else ''. Rules only, so check the posting before relying on it."""
    t = re.sub(r"\s+", " ", text or "")
    for m in NO_SPONSOR.finditer(t):
        s = t[max(0, m.start() - 30): m.end() + 40].strip()
        if SPONSOR_OK.search(t[max(0, m.start() - 60): m.end() + 60]) and not re.search(r"\bnot\s+(?:able|available)", m.group(0), re.I):
            continue
        return s[:140]
    return ""

# ----- AI-automation roles with a generic title ------------------------------
# e.g. LSEG "Technical Specialist": the title says nothing, the description is all
# GenAI / Python / SQL / automation / STP / data-quality work. Only used when the
# title matched nothing else; the job goes to ai_native for the agent to judge.
DESC_AI   = re.compile(r'generative\s+ai|\bgen\s*ai\b|\bllms?\b|machine\s+learning|intelligent\s+automation|\bagentic\b'
                       r'|\bai\s+(?:adoption|tools?|solutions?|enabled|agents?|governance)|\bai[\s-]+(?:powered|driven)', re.I)
DESC_AUTO = re.compile(r'automat\w*|straight[\s-]through|\bstp\b|process\s+(?:improvement|simplification|efficiency|excellence)'
                       r'|manual\s+(?:effort|activities|intervention|work|tasks)|reconciliation|data[\s-]quality'
                       r'|exception\s+(?:report\w*|monitoring|management)|quality\s+controls?', re.I)
DESC_TOOL = re.compile(r'\bpython\b|\bsql\b|power\s+automate|\bapis?\b|power\s+bi|\buipath\b|\bn8n\b|\bzapier\b', re.I)
GENERIC_ROLE = re.compile(r'\b(specialist|analyst|associate|consultant|expert|sme|officer|executive|lead|manager|partner|owner|strategist)\b', re.I)
GENERIC_NOT  = re.compile(r'\b(engineer\w*|developer|sdet|qa|test\w*|security|sales|marketing|recruit\w*|hr|payroll|audit|accountant'
                          r'|accounting|finance|network|devops|support|intern|scientist|administrator|designer|data\s+analyst|reporting|mis)\b', re.I)

def is_desc_ai_automation(title, text):
    """True when a generic non-engineering title hides an AI / automation / data-quality job."""
    t, d = title or "", text or ""
    if not GENERIC_ROLE.search(t) or GENERIC_NOT.search(t):
        return False
    return (len({m.lower() for m in DESC_AI.findall(d)}) >= 2 and len(DESC_AUTO.findall(d)) >= 5
            and len({m.lower() for m in DESC_TOOL.findall(d)}) >= 2)

# ----- JD first: what the work is, whatever the title says -------------------
# Distinct phrases of four kinds in the description. Your priority 1 (AI ops /
# solutions / business execution with a pinch of tech) needs some of each.
JD_AI   = re.compile(r'generative\s+ai|\bgen\s*ai\b|\bllms?\b|large\s+language|machine\s+learning|\bagentic\b|ai\s+agents?'
                     r'|\bcopilot\b|prompt\s+engineering|intelligent\s+automation|\bai[\s-]+(?:powered|driven|enabled|first|native)'
                     r'|\bai\s+(?:adoption|tools?|solutions?|enablement|operations|governance|use\s+cases?|initiatives?|workflows?'
                     r'|models?|platforms?|transformation|deployment|implementation)', re.I)
JD_OPS  = re.compile(r'\bautomat\w*|\bworkflows?\b|process\s+(?:improvement|optimi[sz]ation|re-?design|excellence|simplification)'
                     r'|operational\s+(?:efficiency|excellence)|straight[\s-]through|\brpa\b|no[\s-]code|low[\s-]code|\bn8n\b'
                     r'|zapier|power\s+automate|internal\s+tools', re.I)
JD_BIZ  = re.compile(r'cross[\s-]functional|stakeholders?|business\s+case|operating\s+model|\bkpis?\b|strategy\s+execution'
                     r'|transformation|implementation|deployment|\badoption\b|change\s+management|solution\s+design|use\s+cases?'
                     r'|business\s+outcomes|\broi\b|go[\s-]live|rollout', re.I)
JD_TECH = re.compile(r'\bpython\b|\bsql\b|\bapis?\b|integrations?|power\s+bi|dashboards?|\bjson\b|webhooks?|\bcrm\b'
                     r'|salesforce|servicenow', re.I)
# a job that is really software engineering, whatever its title
JD_ENG  = re.compile(r'(?:design|build|write|develop)\w*\s+(?:scalable|production|high[\s-]quality|robust)\s+'
                     r'(?:code|software|services|systems|backend)|code\s+reviews?|microservices|\bci/cd\b|kubernetes|unit\s+tests?', re.I)
# titles a JD can never promote (other functions, even if the JD talks about AI)
JD_TITLE_NOT = re.compile(r'\b(engineer\w*|developer|sdet|qa|test\w*|security|sales|marketing|recruit\w*|hr|hrbp|payroll|audit\w*'
                          r'|accountant|accounting|finance|financial|network|devops|support|intern|scientist|science|administrator'
                          r'|designer|data\s+analyst|reporting|mis|legal|counsel|account\s+executive|business\s+development|tax'
                          r'|treasury|accounts?\s+management|key\s+accounts?|strategic\s+accounts?|customer\s+service|deal\s+desk'
                          r'|java|iot)\b', re.I)

def jd_signals(text):
    """(ai, ops, biz, tech, eng) - distinct matches of each kind in the description."""
    d = text or ""
    n = lambda rx: len({m.lower() for m in rx.findall(d)})
    return n(JD_AI), n(JD_OPS), n(JD_BIZ), n(JD_TECH), len(JD_ENG.findall(d))

def jd_level(text):
    """'rescue' - clearly priority-1 work (strong enough to list a job its title missed),
    'focus' - priority-1 work, 'tech' - some AI / automation / tech, 'none' - none of it,
    None - no description to judge."""
    if len(text or "") < 300:
        return None
    a, o, b, te, eng = jd_signals(text)
    if eng >= 2:
        return "tech"
    if a >= 3 and o >= 2 and b >= 4 and te >= 1:
        return "rescue"
    if a >= 2 and o >= 2 and b >= 3 and te >= 1:
        return "focus"
    return "none" if a == 0 and o == 0 and te == 0 else "tech"

def classify_job(title, text):
    """JD first. Returns (group, reason, focus); focus orders jobs inside a group:
    0 = priority 1 (AI ops / solutions / business execution with tech), 1 = AI / tech
    product or program, 2 = the rest. The title is only a fallback when there is no
    description, and still rules out other functions (engineering, sales, HR ...)."""
    t = title or ""
    group, reason = classify_title(t)
    focus = focus_rank(t)
    level = jd_level(text)
    if level is None:
        return group, reason, focus
    if HARD_SENIOR.search(t) or reason == "engineering role" or JD_TITLE_NOT.search(t):
        return group, reason, focus
    if level == "rescue" or (level == "focus" and group != "reject"):
        return "core", f"JD: AI ops / solutions / execution work ({reason})", 0
    if group == "reject" and is_desc_ai_automation(t, text):
        return "core", "JD: AI automation / data-quality work", 0
    if group != "reject" and focus == 0 and level == "none":
        return group, reason + "; JD has no AI / automation / tech", 2
    return group, reason, focus

def worth_reading(title):
    """True when a job's description can matter for this title, so a collector
    should fetch it: the title passes, or it is a generic role title (Specialist,
    Analyst, Manager ...) that classify_job may still rescue from its JD.
    Checked on 1,620 stored Workday jobs: 533 pass; the only JD rescue left out
    ("Adv. Eng. II, Invest Tech") was judged skip."""
    t = title or ""
    group, reason = classify_title(t)
    if group != "reject":
        return True
    if HARD_SENIOR.search(t) or reason == "engineering role" or JD_TITLE_NOT.search(t):
        return False
    return bool(GENERIC_ROLE.search(t))

def focus_rank(title):
    """Order inside a group - your focus first:
    0 = AI operations / solutions / business execution / automation / business systems,
    1 = AI or technical product / program roles, 2 = everything else."""
    t = title or ""
    if (is_family(t) or is_ai_auto(t) or is_ai_solutions(t) or is_strat_target(t) or is_ops_target(t)
            or is_biz_systems(t) or (CHANGE_ROLE.search(t) and not NOT_CHANGE.search(t))
            or (AI_WORD.search(t) and AI_SHAPE.search(t) and not PM_ROLE.search(t))):
        return 0
    if is_top(t) or is_target(t) or CORE_KEEP.search(t):
        return 1
    return 2

# ----- job families from the profile review (24 Dec 2026) --------------------
# Titles from the enterprise job-family map that no other rule covered.
# core: transformation, product ops, business / enterprise applications,
# integration, programme delivery, AI adoption / governance / agents, process
# intelligence, platform, solutions delivery, BFSI technology.
# adjacent (researched last, listed as analyst roles): BI / data / reporting,
# revenue / sales systems / partner operations.
FAM_CORE = re.compile(r"""
    \b(?:transformation|operating\s+model|re-?engineering|continuous\s+improvement|business\s+excellence)\b
      .*\b(?:analyst|associate|specialist|consultant|manager|lead|office|officer|owner|partner|coordinator)\b
  | \btransformation\s+office\b
  | \benterprise\s+change\b | \bai\s+change\b
  | \bproduct\s+(?:performance|implementation|adoption|lifecycle|quality)\b
  | \b(?:business|enterprise)\s+applications?\b
  | \bapplications?\s+(?:analyst|portfolio|lifecycle|implementation|owner)\b
  | \b(?:enterprise|api|application|vendor|data)?\s*integration\s+(?:analyst|business\s+analyst|coordinator|specialist|program\w*|manager|lead)\b
  | \bbusiness\s+relationship\s+manag\w*
  | \b(?:enterprise|technology|technical|business|transformation|implementation|integration|ai\s+transformation|automation)\s+program(?:me)?\s+(?:analyst|coordinator|associate|manager)\b
  | \bprogram(?:me)?\s+delivery\b | \btechnical\s+delivery\s+manager\b | \bpmo\b
  | \bai\s+(?:transformation|adoption|controls|process|agent|workflow|business\s+systems)\b
  | \bagent\s+(?:workflow|performance)\b
  | human[\s-]+in[\s-]+the[\s-]+loop | \bhuman\s+oversight\b | \bmodel\s+output\s+validation\b
  | \boperational\s+(?:performance|intelligence)\b | \bbusiness\s+planning\s+analyst\b
  | \bmanagement\s+operations\b
  | \benterprise\s+(?:operations|process|platform|solutions?|implementation|systems|data)\b
  | \b(?:business\s+)?process\s+(?:owner|governance|intelligence|mining|orchestration|management\s+analyst)\b
  | \bworkflow\s+(?:governance|architect)\b | \bautonomous\s+operations\b | \bprocess\s+architect\b
  | \bsolution\s+(?:delivery|manager)\b | \bassociate\s+solution\s+manager\b
  | \bimplementation\s+(?:specialist|manager|lead|consultant|analyst)\b
  | \bbusiness\s+technology\b | \btechnology\s+(?:business\s+partner|partner\s+manager|controls)\b
  | \bservice\s+management\s+analyst\b | \bitsm\b | \bit\s+governance\b
  | \b(?:technical|platform)\s+enablement\b | \bplatform\s+operations\b
  | \b(?:banking|lending|financial\s+services|risk(?:\s+operations)?|credit)\s+(?:transformation|systems|platform|technology)\b
  | \b(?:financial|banking)\s+product\s+operations\b | \bcredit\s+operations\s+analyst\b
  | \bautomation\s+(?:program\w*|business\s+analyst)\b
  | \bforward[\s-]+deployed\b
  | \b(?:enterprise|business)\s+solutions?\s+engineer\b
  | \b(?:customer\s+)?solutions?\s+architect\s*[-–—,]?\s*associate\b | \bassociate\s+solutions?\s+architect\b
""", re.I | re.X)
FAM_ADJ = re.compile(r"""
    \bbusiness\s+intelligence\b | \bbi\s+(?:analyst|developer)\b
  | \bbusiness\s+(?:analytics|reporting)\b | \b(?:operations|revenue|analytics)\s+(?:analytics|enablement|product)\b
  | \bdata\s+(?:operations|quality|governance|platform\s+operations|product\s+operations)\b
  | \bbusiness\s+data\s+operations\b
  | \bmanagement\s+information\s+systems?\b | \bmis\s+analyst\b
  | \bsales\s+(?:systems|technology|performance)\b | \bcommercial\s+operations\b
  | \bpartner\s+enablement\b | \bchannel\s+operations\b | \bbusiness\s+development\s+operations\b
  | \bcustomer\s+lifecycle\s+operations\b
""", re.I | re.X)
FAM_NOT = re.compile(r'\b(software|backend|back[-\s]end|front[-\s]?end|full[-\s]?stack|devops|sre|site\s+reliability'
                     r'|data\s+engineer\w*|ml\s+engineer|machine\s+learning|network|security\s+engineer|qa|tester|test'
                     r'|intern|internship|trainee|data\s+entry|clinical|nurs\w*|hospital|mechanical|electrical|civil'
                     r'|plant|manufacturing|warehouse|hr|human\s+resources|payroll|recruit\w*|talent|apprentice\w*'
                     r'|head|dgm|agm|contracts?|engineer\w*|developer\w*|programmer)\b', re.I)
# engineer words that are not engineering jobs (removed before FAM_NOT is checked)
FAM_ENG_OK = re.compile(r're-?engineering|\b(?:enterprise|business)\s+solutions?\s+engineer\b', re.I)

def job_family(title):
    """'core' / 'adjacent' / '' for the job-family titles above. Coding roles
    (incl. plain Forward Deployed Engineer) stay out; business-side
    forward-deployed / solutions titles are in."""
    t = title or ""
    if FAM_NOT.search(FAM_ENG_OK.sub(" ", t)):
        return ""
    if FAM_CORE.search(t):
        return "core"
    if FAM_ADJ.search(t):
        return "adjacent"
    return ""

def classify_title(title):
    """Return (group, reason). group in reject/core/ai_native/product/adjacent.
    product = plain Product Manager / Owner / Program Manager with no AI or tech angle.

    Senior / Lead / etc. are not judged here - main() checks their years."""
    t = title or ""
    ai = bool(AI_WORD.search(t) and AI_SHAPE.search(t))
    # Director / VP / Chief is too senior for anyone.
    if HARD_SENIOR.search(t):
        return "reject", "too senior (title)"
    # AI Solutions Architect and Customer Success roles are wanted (see below).
    if is_ai_solutions(t):
        return "core", "AI solutions architect / forward-deployed"
    if is_customer_success(t):
        return "core", "customer success"
    if is_biz_systems(t):
        return "core", "business systems / technology consulting"
    kind = consultant_kind(t)
    if kind:
        return "core", {"ai": "AI / GenAI consultant", "platform": "platform consultant (SAP, Salesforce ...)",
                        "technical": "technical / solution consultant"}[kind]
    fam = job_family(t)
    if fam:
        return fam, ("job family (transformation / systems / AI / programme / process / platform)"
                     if fam == "core" else "job family (BI / data / revenue & sales systems)")
    # Software engineering is out, whatever else the title says.
    if is_swe(t):
        return "reject", "engineering role"
    # Your top combinations, in any word order.
    if is_top(t):
        return "core", "top combination"
    if is_family(t):
        return "core", "AI ops / business systems / transformation / solutions family"
    # Your target titles (see above) - all core.
    if is_target(t):
        if PRIORITY.search(t):
            if re.search(r'product\s+owner', t, re.I) and not PRODUCT_QUAL.search(t) and not PROGRAM_QUAL.search(t):
                return "product", "plain Product Owner (no AI / tech angle)"
            return "core", "TPM / Product Owner"
        if CHANGE_ROLE.search(t) or is_ai_auto(t):
            return "core", "AI / automation / transformation role"
        if is_ops_target(t):
            return "core", "tech / product operations manager"
        if is_strat_target(t):
            return "core", "strategy / business operations / transformation"
        return "core", "program or product role with a target qualifier"
    if CORE_KEEP.search(t):
        return "core", "product ops / specialist / technical product"
    if CORE.search(t):
        return "product", "plain product title (no AI / tech angle)"
    if CORE_PROGRAM.search(t):
        return "product", "plain program manager"
    if CORE_ENTERPRISE.search(t):
        return "core", "business systems / enterprise role"
    # engineering is excluded even when AI signals are present (e.g. "Forward
    # Deployed Engineer") - she is moving away from engineering roles.
    if re.search(r'\b(engineer|engineering|developer|sde|programmer|architect|architects)\b', t, re.I):
        return "reject", "engineering role"
    if ai:   # AI ops / deployment / enablement / solutions titles: your focus
        return "core", "AI ops / deployment / enablement role"
    if ADJ.search(t):
        return "adjacent", "adjacent role"
    if EXCLUDE_FUNC.search(t):
        return "reject", "non-product function"
    return "reject", "no title match"

# ----- experience -------------------------------------------------------------
# All reading of years lives in experience.py (shared with the agent and report).
# Kept here for the modules that import them from filter_jobs.
def parse_exp(text):
    """Highest REQUIRED minimum years in a text, or None (preferred figures don't count)."""
    return experience.parse_exp(text)

def decide_exp(exp_min, senior=False):
    """Return (verdict, label) for a required minimum. verdict in pass/reject.
    `senior` is kept for old callers: the 4-year senior-title rule is gone (4 years is eligible)."""
    if exp_min is None:
        return "pass", "exp unstated"
    if exp_min >= REJECT_AT_YEARS:
        return "reject", f"{exp_min:g}y"
    if exp_min == REJECT_AT_YEARS - 1:
        return "pass", f"{exp_min:g}y (stretch)"
    return "pass", f"{exp_min:g}y"

def save_assessments(con, items):
    """Store each job's structured experience assessment (jobs.db, table experience)
    and write experience_decisions.jsonl: one line per job, why it passed or failed."""
    con.execute("""CREATE TABLE IF NOT EXISTS experience (
        uid TEXT PRIMARY KEY, assessed_at TEXT, version TEXT, status TEXT,
        mandatory_min REAL, mandatory_max REAL, preferred_min REAL, preferred_max REAL,
        description_chars INT, confidence REAL, reason TEXT, assessment TEXT)""")
    now = datetime.now(timezone.utc).isoformat()
    con.executemany(
        "INSERT OR REPLACE INTO experience VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        [(uid, now, a["version"], a["experience_status"], a["mandatory_min_years"], a["mandatory_max_years"],
          a["preferred_min_years"], a["preferred_max_years"], a["description_chars"], a["confidence"],
          a["reason"], json.dumps(a, ensure_ascii=False)) for uid, a, _ in items])
    con.commit()
    with open(DECISIONS, "w", encoding="utf-8") as f:
        for uid, a, meta in items:
            f.write(json.dumps({"stage": "filter", "uid": uid, **meta,
                                "status": a["experience_status"], "mandatory_min_years": a["mandatory_min_years"],
                                "preferred_min_years": a["preferred_min_years"], "reason": a["reason"],
                                "confidence": a["confidence"], "evidence": [
                                    {k: r[k] for k in ("quote", "min_years", "max_years", "requirement", "scope",
                                                       "domain", "source", "start", "end")}
                                    for r in a["experience_evidence"]]}, ensure_ascii=False) + "\n")

# ----- location tiering -----------------------------------------------------
def loc_tier(city, remote_india, location_raw):
    if city in LOC_REJECT:
        return "reject", city
    if city in LOC_P1:
        return "p1", city
    if remote_india:
        return "p1", "Remote India"       # remote counts as first choice
    if city in LOC_P2:
        return "p2", city
    bits = {b.strip().lower() for b in re.split(r"[|,;]", location_raw or "")}
    if not city and bits - {"", "india", "in", "in india"} in ({"karnataka"}, {"in-ka"}):
        return "p1", "Karnataka"          # state only, no city given
    if city in LOC_REVIEW:
        return "review", city
    # India but city unknown -> list, don't decide (your instruction)
    return "review", (location_raw or "India")

TIER_RANK = {"p1": 0, "p2": 1, "review": 2}
GROUP_ORDER = ["core", "ai_native", "product", "adjacent"]

def main():
    days = LAST_DAYS
    if "--days" in sys.argv:
        days = float(sys.argv[sys.argv.index("--days") + 1])   # e.g. --days 1 = last 24h
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    rows = con.execute(
        "SELECT * FROM jobs WHERE posted_at > ? ORDER BY posted_at DESC",
        (cutoff.isoformat(),)).fetchall()

    assessments = []     # (uid, assessment, info) for every job that reached the experience check
    kept = []
    seen_roles = set()   # drop repeat postings of the same role (company+title+city)
    counts = {g: 0 for g in GROUP_ORDER + ["reject"]}
    for r in rows:
        # one row per posting link. (Same company+title+city can be two genuinely
        # different openings - e.g. two "Product Manager II" on different teams.)
        role_key = r["url"]
        if role_key in seen_roles:
            continue
        if (r["source_id"] or "").lower() in BLOCKLIST:
            counts["reject"] += 1
            continue
        tgroup, treason, focus = classify_job(r["title"], r["description"])
        if tgroup == "reject":
            counts["reject"] += 1
            continue
        ltier, lname = loc_tier(r["city"], r["remote_india"], r["location_raw"])
        if ltier == "reject":
            counts["reject"] += 1
            continue
        # description and title ("(8-12 years)", "7+ Yrs") both count: Workday jobs often have no description
        a = experience.assess(r["description"], r["title"])
        exp_label = experience.label(a)
        meta = {"company": r["company"], "title": r["title"], "url": r["url"], "ats": r["ats"]}
        if a["experience_status"] == "REJECTED":
            assessments.append((r["uid"], a, {**meta, "outcome": "rejected: experience"}))
            counts["reject"] += 1
            continue
        assessments.append((r["uid"], a, {**meta, "outcome": "kept"}))
        group = tgroup
        seen_roles.add(role_key)
        counts[group] += 1
        kept.append({
            "group": group, "company": r["company"], "title": r["title"],
            "location": lname, "tier": ltier, "exp": exp_label,
            "posted_at": r["posted_at"][:10], "url": r["url"],
            "priority": focus + 1, "why": treason, "exp_status": a["experience_status"],
        })

    # sort: group order, then your focus judged from the JD (AI ops / solutions /
    # business execution first), then location tier, then date
    kept.sort(key=lambda j: (GROUP_ORDER.index(j["group"]),
                             j["priority"],
                             TIER_RANK.get(j["tier"], 9),
                             j["posted_at"]), reverse=False)

    save_assessments(con, assessments)
    con.close()
    # last guard before the shortlist is written: nothing rejected on experience gets in
    kept = [j for j in kept if j["exp_status"] != "REJECTED"]
    with open(EXPORT, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["group", "priority", "company", "title",
                                          "location", "exp", "posted_at", "url", "why", "exp_status"])
        w.writeheader()
        for j in kept:
            w.writerow({k: j[k] for k in w.fieldnames})

    total_in = len(rows)
    print(f"Scanned {total_in} India jobs from the last {days} day(s).\n")
    for g in GROUP_ORDER:
        group_jobs = [j for j in kept if j["group"] == g]
        if not group_jobs:
            continue
        print(f"=== {g.upper()} ({len(group_jobs)}) ===")
        for j in group_jobs:
            print(f"  P{j['priority']} [{j['tier']:<6}] {j['company']:<14} {j['title'][:50]:<50} "
                  f"| {j['location']:<16} | {j['exp']}")
        print()
    print(f"Kept {len(kept)}  |  Rejected {counts['reject']}"
          f"  (experience: {sum(a['experience_status'] == 'REJECTED' for _, a, _ in assessments)} rejected,"
          f" {sum(a['experience_status'] == 'UNKNOWN' for _, a, _ in assessments)} unknown - no description)")
    print("  " + " ".join(f"{g}={counts[g]}" for g in GROUP_ORDER))
    print(f"Exported -> {EXPORT.name}")

if __name__ == "__main__":
    main()
