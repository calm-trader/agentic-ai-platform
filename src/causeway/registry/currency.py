"""ISO 4217 minor units. Private units and codes with no defined scale stay exact."""

from decimal import Decimal

from ..contracts.identity import Identity

_PLACES = {
    code: places
    for places, codes in {
        0: "BIF CLP DJF GNF ISK JPY KMF KRW PYG RWF UGX UYI VND VUV XAF XOF XPF",
        2: """
        AED AFN ALL AMD ANG AOA ARS AUD AWG AZN BAM BBD BDT BGN BMD BND BOB BOV BRL BSD
        BTN BWP BYN BZD CAD CDF CHE CHF CHW CNY COP COU CRC CUP CVE CZK DKK DOP DZD EGP
        ERN ETB EUR FJD FKP GBP GEL GHS GIP GMD GTQ GYD HKD HNL HTG HUF IDR ILS INR IRR
        JMD KES KGS KHR KPW KYD KZT LAK LBP LKR LRD LSL MAD MDL MGA MKD MMK MNT MOP MRU
        MUR MVR MWK MXN MXV MYR MZN NAD NGN NIO NOK NPR NZD PAB PEN PGK PHP PKR PLN QAR
        RON RSD RUB SAR SBD SCR SDG SEK SGD SHP SLE SLL SOS SRD SSP STN SVC SYP SZL THB
        TJS TMT TOP TRY TTD TWD TZS UAH USD USN UYU UZS VED VES WST XCD XCG YER ZAR ZMW
        ZWG ZWL
        """,
        3: "BHD IQD JOD KWD LYD OMR TND",
        4: "CLF UYW",
    }.items()
    for code in codes.split()
}


def places(currency: str) -> int | None:
    return _PLACES.get(Identity.currency(currency))


def display_amount(amount: Decimal, currency: str | None) -> str:
    """Pad the minor units in a packet. Never round a stored or private amount."""
    places = _PLACES.get(Identity.currency(currency) if currency else "", 2)
    whole, _, rest = f"{amount:,f}".partition(".")
    fraction = rest.ljust(places, "0")
    return whole + ("." + fraction if fraction else "")
