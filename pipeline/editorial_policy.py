"""Deterministic news priority and per-story spending gates.

Only current source headlines/excerpts participate; archive context, model
output and persisted priority flags cannot grant paid fallback permission.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass

from common import is_major_operational_event, is_taiwan_airline_story


def matches(pattern: str, text: str) -> bool:
    return re.search(pattern, text, re.I) is not None


@dataclass(frozen=True)
class NewsPolicy:
    priority: str
    paid_allowed: bool
    reason: str


@dataclass(frozen=True)
class PublicationRoute:
    route: str  # standalone or industry_roundup
    reason: str


def publication_route(group: dict) -> PublicationRoute:
    """Conservatively route routine industry updates before publication.

    An unclear story stays standalone. The rules use current source headlines
    and excerpts only; historical context and model prose cannot demote news.
    """
    policy = news_policy(group)
    if (policy.priority == "urgent" or policy.reason == "taiwan_relevance"
            or group.get("groupKind") == "safety_roundup"):
        return PublicationRoute("standalone", policy.reason)
    items = [item for item in group.get("items", [])
             if isinstance(item, dict) and not item.get("backgroundCompanion")]
    title = " ".join(str(item.get("title") or "") for item in items)
    excerpt = " ".join(str(item.get("summary") or "") for item in items)
    text = title + " " + excerpt
    # A broad safety or regulatory headline stays visible even when it also
    # contains routine words such as partnership, test or software.
    if matches(r"\b(?:crash|fatal|injur\w*|emergency|incident|investigation|"
               r"runway incursion|airworthiness directive|final rule|"
               r"safety alert|bomb threats?|fighter escorts?|hijack\w*|evacuat\w*)\b"
               r"|空難|傷亡|緊急|事故|調查|適航指令|最終規則|炸彈威脅|劫機|疏散", title):
        return PublicationRoute("standalone", "safety_or_regulatory_headline")
    if (matches(r"\b(?:airport|terminal)\b|機場|航廈|机场|航站楼|空港|ターミナル", title)
            and matches(r"\b(?:died|dies|deaths?|killed)\b|身亡|死亡|転落死|墜落死", title)):
        return PublicationRoute("standalone", "airport_fatality")
    if (matches(r"\b(?:on[- ]time (?:performance|arrivals?|rates?)|punctual\w*)\b|準點率|正點率",
                title)
            and matches(r"\b(?:ranks?|ranked|ranking|least punctual|most punctual|"
                        r"among \d+|lowest|highest|last place|first place)\b"
                        r"|排名|名列|墊底|垫底", text)):
        return PublicationRoute("standalone", "comparative_punctuality")
    if policy.priority == "niche":
        return PublicationRoute("industry_roundup", policy.reason)
    if matches(r"\blounge seating\b|貴賓室座位", title):
        return PublicationRoute("industry_roundup", "routine_lounge_seating")
    if (matches(r"\b(?:XML|API|publication history)\b|資料格式|出版歷史", title)
            and matches(r"\b(?:rules?|publications?|documents?)\b|規則|文件", title)):
        return PublicationRoute("industry_roundup", "document_format_update")
    if (matches(r"\b(?:profit|earnings|revenue|quarterly results)\b|獲利|營收|季報", title)
            and matches(r"\b(?:rises?|climbs?|grows?|growth|reports?|results|falls?|drops?)\b"
                        r"|成長|增加|公布|下滑", title)):
        return PublicationRoute("industry_roundup", "routine_business_results")
    if policy.reason in {"routine_development_or_military_test",
                         "general_aviation_procurement",
                         "small_aviation_services_transaction",
                         "concept_display", "routine_fleet_assets"}:
        return PublicationRoute("industry_roundup", policy.reason)
    # Agreements and plans are not completed production, certification or
    # passenger service. A confirmed system-wide effect is never demoted.
    if matches(r"\b(?:memorandum of understanding|mou|joins? production|"
               r"agreement to develop|partners? (?:to develop|on design|"
               r"on development)|collaborat\w* (?:to develop|on design))\b"
               r"|合作備忘錄|合作開發|生產合作", title):
        return PublicationRoute("industry_roundup", "routine_partnership")
    if (matches(r"\b(?:acquir\w*|buys?|purchase\w*)\b|收購", title)
            and matches(r"\b(?:software|platform|flightscape)\b|軟體|平台", text)):
        return PublicationRoute("industry_roundup", "software_transaction")
    if (matches(r"\b(?:demonstrat\w*|prototype|concept|test flight|trial flight|"
               r"heliport|fixed-wing landing)\b|示範|原型機|試飛|直升機坪", title)
            and matches(r"\b(?:aircraft|airplane|flight|heliport|helicopter)\b"
                        r"|飛機|飛行|直升機", text)):
        return PublicationRoute("industry_roundup", "isolated_demonstration")
    if (matches(r"\b(?:orders?|purchases?|buys?)\b|訂購|採購", title)
            and matches(r"\b(?:helicopters?|h135|h145)\b|直升機", text)):
        quantities = [int(n) for n in re.findall(
            r"\b(\d{1,3})\s+(?:new\s+)?(?:h135|h145|helicopters?)\b",
            text, re.I)]
        words = {"one": 1, "two": 2, "three": 3, "four": 4,
                 "five": 5, "six": 6, "seven": 7, "eight": 8,
                 "nine": 9, "ten": 10}
        quantities.extend(value for word, value in words.items()
                          if matches(rf"\b{word}\s+(?:new\s+)?(?:h135|h145|helicopters?)\b", text))
        if quantities and max(quantities) < 20:
            return PublicationRoute("industry_roundup", "small_helicopter_order")
    return PublicationRoute("standalone", "ordinary_news")


def news_policy(group: dict) -> NewsPolicy:
    if is_major_operational_event(group):
        return NewsPolicy("urgent", True, "major_operational_disruption")
    items = [item for item in group.get("items", [])
             if isinstance(item, dict) and not item.get("backgroundCompanion")]
    # Headline-led signals prevent a routine story's historical background
    # (including accidents or future certification goals) buying a paid call.
    title = " ".join(str(item.get("title") or "") for item in items)
    excerpt = " ".join(str(item.get("summary") or "") for item in items)
    text = title + " " + excerpt
    safety = matches(
        r"\b(?:crash(?:es|ed)?|fatal(?:ities)?|deadly|midair collision|"
        r"runway (?:collision|excursion|incursion)|emergency landing|"
        r"uncontained engine failure)\b|墜機|空難|跑道碰撞|衝出跑道|迫降", title)
    disruption = matches(
        r"\b(?:fleet[- ]wide grounding|grounds? (?:all|entire)|"
        r"airport (?:closed|closure)|airspace (?:closed|closure)|"
        r"mass cancellations?|nationwide (?:strike|outage)|bankruptcy|ceases all operations|"
        r"hundreds of (?:flights|cancellations)|thousands of (?:flights|passengers))\b"
        r"|全面停飛|機場關閉|空域關閉|大規模取消|全國罷工|聲請破產|全面停航", title)
    # Specific limited authorizations are not full type/commercial approvals.
    limited = matches(r"special airworthiness|market surveys?|特別適航|市場調查", text)
    major_approval = not limited and matches(
        r"\b(?:type certification|type certificate|commercial passenger (?:service|operations))\b"
        r"|型別認證|型別合格證|正式商業載客", title) and matches(
        r"\b(?:receives?|grants?|awarded|approved|obtains?|begins?|launches?)\b"
        r"|取得|獲得|核發|核准|開始|啟動", title)
    explainer = matches(
        r"^(?:why|how|what|when|could|can|will|does|do|is|are|should)\b"
        r"|[?？]|為何|如何|是否", title)
    if matches(r"\bcrash[- ]tests?\b|crashworthiness|碰撞測試|墜落測試", title):
        safety = False
    if matches(r"\b(?:aims?|plans?|targets?|expects?|seeks?|could|may|will)\b"
               r"|目標|計畫|預計|力拚", title):
        major_approval = False
    if not explainer and (safety or disruption or major_approval):
        return NewsPolicy("urgent", True, "safety_or_major_operational_event")

    if (not explainer and not matches(r"\b(?:propos\w*|plans?|considers?|may|could)\b|擬議|研議|計畫", title)
            and matches(r"\b(?:FAA|EASA|CAA|aviation authority)\b|民航局|航空安全局", title)
            and matches(r"\b(?:issues?|mandates?|orders?|bans?|revokes?)\b|發布|要求|下令|禁止|撤銷", title)
            and matches(r"airworthiness directive|mandatory inspection|operating (?:ban|certificate)|適航指令|強制檢查|營運許可", title)):
        return NewsPolicy("urgent", True, "major_regulatory_action")

    # Taiwan relevance comes from current headlines/excerpts, including a
    # foreign carrier's Taiwan flights. Weather alone never implies disruption.
    taiwan = (
        is_taiwan_airline_story({"title": title, "summary": excerpt})
        or matches(
            r"\b(?:taiwan|taiwanese|taipei|taoyuan|kaohsiung|songshan|"
            r"taichung|tainan|hualien|taitung|penghu|kinmen|matsu|"
            r"chiayi|hengchun|green island|lanyu)\b"
            r"|臺灣|台灣|臺北|台北|桃園|高雄|松山機場|臺中|台中|臺南|台南"
            r"|花蓮|臺東|台東|澎湖|馬公|金門|馬祖|南竿|北竿|嘉義|恆春"
            r"|綠島|蘭嶼|七美|望安|臺海|台海|共機|漢翔|中科院", text)
        or re.search(r"\b(?:TPE|KHH|RMQ|TNN|HUN|TTT|MZG|KNH|"
                     r"LZN|MFK|CYI|HCN|GNI|KYD|CMJ|WOT)\b", text) is not None
        # Bare TSA also names the US Transportation Security Administration.
        or re.search(r"[（(]TSA[）)]", text) is not None
        or any(item.get("source") == "CAA Taiwan" for item in items)
    )
    if taiwan:
        return NewsPolicy("standard", True, "taiwan_relevance")

    development_test = (
        matches(r"\b(?:test(?:s|ing)?|tested|trial|demonstrat\w*)\b|測試|試驗|展示", title)
        and matches(r"\b(?:aircraft|airplane|helicopters?|prototype|H140|eVTOL|"
                    r"drone|flight|navy|air force)\b|飛機|直升機|無人機|飛行|海軍|空軍", text))
    military_test = (
        matches(r"\b(?:military|navy|air force|MQ-25)\b|軍用|海軍|空軍", title)
        and (matches(r"\b(?:test|trial|demonstrat\w*)\b|測試|試驗", excerpt)
             or matches(r"remotely controls?|remote control|control link|遠端控制", title)))
    local_passenger_transfer = (
        matches(r"\bpassengers?\b|旅客", text)
        and matches(r"(?<![A-Za-z])(?:airport|airlines?)(?![A-Za-z])|機場|航空", text)
        and (matches(r"\b(?:bus(?:es)?|coaches|road (?:journeys?|transfers?))\b"
                     r"|巴士|公路接駁|改道|改經", text)
             or matches(r"\broute\w* .{0,60}passengers? (?:through|via)\b"
                        r"|\bairport .{0,30}hours? away\b", title)))
    counter_drone_policy = (
        matches(r"\bdrones?\b|無人機", title)
        and matches(r"\b(?:powers?|laws?|legislation|authorit\w*|rights?)\b"
                    r"|權限|法律|法規|立法", title)
        and matches(r"\b(?:consider\w*|weigh\w*|propos\w*|expand\w*|"
                    r"allow\w*|giving|passes?|passed)\b|研議|考慮|擴大|允許|通過", title))
    route_schedule_update = (
        matches(r"\broutes?\b|flight schedules?|nonstop services?|航線|航班|班表", title)
        and matches(r"\b(?:cancel\w*|cuts?|cutting|suspend\w*|ends?|drops?|"
                    r"reduc\w*|resum\w*|seasonal|winter|summer|switch\w*)\b"
                    r"|取消|停飛|停航|減班|減少|恢復|冬季|夏季|季節|調整", title))
    niche = None
    if local_passenger_transfer:
        niche = "local_passenger_rerouting"
    elif counter_drone_policy:
        niche = "regional_counter_drone_policy"
    elif route_schedule_update:
        niche = "routine_route_schedule"
    elif limited or (
            matches(r"\beVTOL\b|advanced air mobility|electric aircraft|電動飛機", text)
            and matches(r"certificat\w*|authori[sz]\w*|allows?|approval|認證|授權|允許", title)):
        niche = "limited_certification"
    elif matches(r"second[- ]seat|customer of size|第二.{0,2}座位|大體型旅客", text):
        niche = "local_passenger_policy"
    elif matches(r"mock[- ]?up|concept (?:aircraft|jet)|全尺寸模型|概念機", title):
        niche = "concept_display"
    elif development_test or military_test:
        niche = "routine_development_or_military_test"
    elif (matches(r"\b(?:civil air patrol|cessna|piston aircraft|general aviation)\b"
                  r"|通用航空|活塞飛機|塞斯納", text)
          and matches(r"\b(?:orders?|purchas\w*|buys?)\b|訂購|採購", title)):
        niche = "general_aviation_procurement"
    elif (matches(r"\b(?:acquir\w*|acquisition|stake|merger)\b|收購|股權|併購", title)
          and matches(r"\b(?:business aviation|business jets?|charter|"
                      r"helicopter services?|philjets)\b"
                      r"|商務航空|商務噴射機|包機|直升機服務", text)):
        niche = "small_aviation_services_transaction"
    elif matches(r"\b(?:sold|sells?|sale[- ]and[- ]leaseback|retires?|"
                 r"retirement|fleet renewal)\b|出售|售出|售後租回|汰換|退役", title):
        niche = "routine_fleet_assets"
    if niche:
        return NewsPolicy("niche", False, niche)
    return NewsPolicy("standard", False, "ordinary_news")


def is_free_provider(provider):
    """Existing free-quota routes; subscription/pay-per-call routes fail closed.

    Gemini/NVIDIA use the project's existing free-quota credentials. OpenRouter
    must explicitly select :free, regardless of AVWIRE_PROVIDER_ORDER overrides.
    """
    name = getattr(provider, "name", "")
    if name in {"nvidia", "groq", "cloudflare"}:
        return True
    if name == "gemini":
        from model_config import FREE_DRAFT_GOOGLE_MODELS
        return getattr(provider, "model", "") in FREE_DRAFT_GOOGLE_MODELS
    return name == "openrouter" and str(getattr(provider, "model", "")).endswith(":free")


def free_first_enabled():
    return os.environ.get("AVWIRE_FREE_FIRST", "").lower() == "true"


def eligible_providers(group, providers):
    if free_first_enabled():
        from model_config import OPENAI_DEFAULT_MODEL
        free = [provider for provider in providers if is_free_provider(provider)]
        terra = next((provider for provider in providers
                      if provider.name == "openai" and provider.model == OPENAI_DEFAULT_MODEL), None)
        return free + ([terra] if terra is not None else [])
    if news_policy(group).paid_allowed:
        return list(providers)
    from luna_editorial import enabled
    ordinary_luna = enabled() and news_policy(group).reason == "ordinary_news"
    return [provider for provider in providers if is_free_provider(provider)
            or (ordinary_luna and getattr(provider, "name", "") == "openai")]
