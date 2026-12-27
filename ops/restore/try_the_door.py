"""Try the second home's back door as a stranger would. Python 3 alone, on your own PC:

    python ops/restore/try_the_door.py NAME HOME --proxies 1|2|3 [--front ADDRESS]

NAME is the site's name. HOME is the address of the home's own proxy: with two or three proxies, the one behind the outer
service. --proxies is the same number as INTEVIA_PROXIES. --front is the outermost proxy's address, where NAME does not point there yet.
It first asks for the sign-in page the right way, so that a site that is not there is never taken for a shut door. There are three
doors to try, at every address that HOME has. It signs nobody in and changes nothing.
  The home's proxy, only with two or three: twice, with addresses it made up and with none. It must refuse, with this site's own
  certificate. A refusal from any other server says nothing about the door. With one proxy this is the front door, and HOME must
  show the sign-in page there with this site's certificate, or it is not known to be the home at all.
  The plain port, 80, with one proxy as with three, in plain http and twice as above. It must lead on to https at this site's own
  name on port 443, or not answer. A phone cannot show this: its browser may go to https by itself.
  The site's own port, with one proxy as with three: a stranger who reaches it has passed every proxy. Nothing may answer there.
It says SHUT only where all are shut. A network can hold a port back, so it is run from a second one too. It knows the port 8080 alone, or the one --site-port gives, and the addresses of HOME alone:
if the provider gives the container an address of its own, or leads another port to it, it is tried by hand.
It ends with 0 for shut, 1 for open, 2 for shut by INTEVIA alone, and 3 where nothing was proved.
"""
import argparse
import errno
import http.client
import re
import socket
import ssl
import sys

MADE_UP = "198.51.100.1, 198.51.100.2"  # Kept for examples: no visitor has them. Two, so that three proxies are counted.
VISITORS = (("with made-up addresses", {"X-Forwarded-For": MADE_UP, "X-Forwarded-Proto": "https"}), ("with none", {}))
#: What a browser says of itself. Many proxies turn away a visitor who says nothing, and that would look like a shut door.
BROWSER = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0 Safari/537.36",
           "Accept": "text/html,application/xhtml+xml", "Accept-Language": "en-GB,en"}
NO_WAY = {errno.ENETUNREACH, errno.EHOSTUNREACH, errno.EAFNOSUPPORT, errno.EADDRNOTAVAIL}
SAID = {
    "open": (1, "OPEN. STOP: do not open this site. The direct reply mentions INTEVIA and does not match either refusal. "
                "Check what answered. Let the home's proxy accept the outer service alone, and try again."),
    "bare": (1, "OPEN. STOP: do not open this site. Its own port answers a stranger, who has then passed every proxy. He can choose the address that the "
                "sign-in limits count, and INTEVIA cannot see it. Let the home's proxy alone reach that port, and try again."),
    "unlocked": (1, "OPEN. STOP: do not open this site. The plain reply mentions INTEVIA over http and does not match either refusal. Do not type anything there. "
                    "Let that port lead everyone on to https, or close it, and try again."),
    "both": (2, "SHUT BY INTEVIA ALONE, AND THE PLAIN PORT IS NOT RIGHT. Two things to mend. The direct reply matches INTEVIA's refusal: "
                "let the proxy accept the outer service alone. And the proxy's plain port {fault}: let it lead everyone on to https at this site's own name, "
                "or close it. Then try again."),
    "half": (2, "SHUT BY INTEVIA ALONE. The direct reply matches INTEVIA's refusal. Do not go on. "
                "Still, mend the proxy: let it accept the outer service alone, and try again."),
    "turned": (2, "SHUT BY INTEVIA ALONE, AT THE PLAIN PORT. The reply over http matches INTEVIA's refusal. Do not go on. "
                  "Still, nothing at all may stay at http, not even a refusal. Let that port lead everyone on to https at this site's own name, or close it, and try again."),
    "unclear": (3, "NOTHING PROVED. The proxy's plain port gave no single clear redirect to https at this site's name on port 443. "
                   "Check the redirect or close the plain port. Do not go on."),
    "away": (3, "NOTHING PROVED. The proxy's plain port leads visitors away from this site, to https at {where}. The destination was not visited. "
                "Let that port lead everyone on to https at this site's own name, or close it, and try again."),
    "beside": (3, "NOTHING PROVED. The site's own port accepts a stranger, and what answers there does not say that it is INTEVIA. Nothing at all may answer there. "
                  "Let the home's proxy alone reach that port, and try again."),
    "plain": (3, "NOTHING PROVED. The proxy's plain port answers a stranger over http and does not lead on to https. No page at all may stay at http, not even a refusal. "
                 "Let that port lead everyone on to https, or close it, and try again."),
    "nowhere": (3, "NOTHING PROVED. No address has this name. It was typed wrong, or the word HOME was left standing. Give the address on the provider's own page."),
    "nothome": (3, "NOTHING PROVED. With one proxy, every address of HOME must show this site's own sign-in page with this site's own certificate, and one did not. "
                   "So it is not known to be the home. Compare the address with the one on the provider's own page, character by character."),
    "strange": (3, "NOTHING PROVED. Something answered that is neither INTEVIA nor a refusal. This is probably not the home's proxy, or it does not know this name."),
    "elsewhere": (3, "NOTHING PROVED. A server refused, and its certificate does not name this site. It may be somebody else's server at a wrong address. "
                     "Compare the address with the one on the provider's own page, character by character. If it is the same, let the home's proxy "
                     "answer with this site's certificate, and try again."),
    "noway": (3, "NOTHING PROVED. This PC cannot reach one of the addresses above, often because its network has no IPv6. Try again from another network, "
                 "such as a phone's."),
    "silent": (3, "NOTHING ANSWERED at one of the addresses above or at all of them. That is what a shut door does, and also what a wrong address does. Compare the "
                  "address with the one on the provider's own page. Do not go on. Check the proxy with the provider and try again."),
    "certificate": (0, "SHUT, at the addresses above. The home's proxy asks for a certificate that a stranger does not have, and the site's own port did not answer this PC. The plain port leads on to https, or did not answer."),
    "refused": (0, "SHUT, at the addresses above. The home's proxy refused a stranger, and the site's own port did not answer this PC. The plain port leads on to https, or did not answer."),
    "past": (0, "SHUT, at the addresses above. The site's own port did not answer this PC. With one proxy that is the only door at the back that this script knows. The plain port leads on to https, or did not answer."),
    "absent": (3, "NOTHING PROVED. The site did not show its sign-in page the right way either, so it may not be there at all. Go back to the step that starts it."),
}
#: Of several answers the gravest is the word for the door: SAID in its own order, but for the front.
GRAVEST = [word for word in SAID if word != "absent"]
#: What is wrong at the plain port, in the words that stand beside a proxy that let a stranger in.
PLAIN_FAULTS = {"turned": "returned a reply matching INTEVIA's refusal over http", "away": "leads visitors away, to https at {where}",
                "unclear": "gave no single clear redirect to this site's name on port 443",
                "plain": "answers over http and does not lead on to https"}


def _names(der, name):
    # Whether a certificate names this site, itself or by a star. Python alone cannot take apart one that this PC does not trust,
    # so its bytes are searched for the name as a whole: the byte before a name is its length.
    star = "*." + name.partition(".")[2]
    return any(bytes([len(one)]) + one.encode() in (der or b"") for one in (name, star))


def ask(address, name, headers=(), port=443, timeout=15):
    """What one address answers for this name: (kind, status, body, whether this PC trusts its certificate, whether that names the site)."""
    trusted, ours = True, False
    while True:
        context = ssl.create_default_context()
        if not trusted:
            context.check_hostname, context.verify_mode = False, ssl.CERT_NONE
        connection = http.client.HTTPSConnection(name, timeout=timeout, context=context)
        try:
            plain = socket.create_connection((address, port), timeout)
        except OSError as failed:
            return "noway" if failed.errno in NO_WAY else "silent", None, "", trusted, ours
        try:
            with plain:
                connection.sock = context.wrap_socket(plain, server_hostname=name)
                ours = _names(connection.sock.getpeercert(binary_form=True), name)
                # A proxy that wants a certificate says so only after the greeting. Listen for that first: a web site says nothing yet.
                connection.sock.settimeout(1)
                try:
                    if not connection.sock.recv(1):
                        return "strange", None, "", trusted, ours
                except TimeoutError:
                    connection.sock.settimeout(timeout)
                connection.request("GET", "/login/", headers={**BROWSER, **dict(headers)})
                answer = connection.getresponse()
                return "answer", answer.status, answer.read(200000).decode("utf-8", "replace"), trusted, ours
        except ssl.SSLCertVerificationError:
            trusted = False  # Not trusted is not shut: ask again without that check, as a stranger can.
        except ssl.SSLError as refused:
            return ("certificate" if "CERTIFICATE_REQUIRED" in str(refused.reason) else "strange"), None, "", trusted, ours
        except TimeoutError:
            return "silent", None, "", trusted, ours
        except (OSError, http.client.HTTPException):
            return "strange", None, "", trusted, ours
        finally:
            connection.close()


def own_port(address, port=8080, timeout=15):
    """What the site's own port says to a stranger, in plain http: "bare" for INTEVIA, "beside" for anything else that takes the connection,
    "silent" where nothing does, and "noway" where this PC cannot get there."""
    for path in ("/_ready", "/login/"):  # The health check is answered without any header. The page is for a site that has none.
        connection = http.client.HTTPConnection(address, port, timeout=timeout)
        try:
            connection.connect()
        except OSError as failed:
            return "noway" if failed.errno in NO_WAY else "silent"
        try:
            connection.request("GET", path, headers=BROWSER)
            answer = connection.getresponse()
            body = answer.read(200000).decode("utf-8", "replace")
            if "INTEVIA" in body or path == "/_ready" and answer.status == 200 and body.strip() == "ready":
                return "bare"
        except (OSError, http.client.HTTPException):
            pass  # It took the connection. What it is does not matter: nothing may answer here.
        finally:
            connection.close()
    return "beside"


# This script runs with python -I, without the website on its import path. The tests compare these replies
# with intevia.home_process. A match describes what came back. It cannot establish who sent it.
REFUSALS = {
    403: ('This is not the way in to INTEVIA.\n'
          '\n'
          'This request did not come through the service that stands in front of this site.\n'
          '\n'
          'Nothing was read and nothing was changed.\n'
          '\n'
          "If you came here by the site's own name, whoever runs it must check INTEVIA_OUTER_PROXIES.\n"),
    503: ('INTEVIA is not open here yet.\n'
          '\n'
          'The proxy in front of it does not say who is asking.\n'
          '\n'
          'Nothing was read and nothing was changed.\n'
          '\n'
          'Whoever runs this site: set X-Forwarded-For and X-Forwarded-Proto at the proxy.\n'),
}


def _turned_away(status, body):
    """Recognise only the complete refusal for that status."""
    return REFUSALS.get(status) == body


def _leads_to(locations, name):
    """Return "" for the expected HTTPS destination, a different DNS name, "?" for uncertainty or None for no HTTPS."""
    if not locations:
        return None
    if len(locations) != 1:
        return "?"
    one = locations[0].strip(" \t")
    if not one[:8].isascii() or one[:8].lower() != "https://":
        return None
    # Accept just the form used on the day. Never echo an undecided address, its path or its query.
    if re.search(r"[\\\s\x00-\x1f\x7f]", one):
        return "?"
    authority = re.split(r"[/#?]", one[8:], maxsplit=1)[0]
    host = authority.removesuffix(":443").removesuffix(".")
    if not host.isascii() or len(host) > 253 or not all(
            re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", label) for label in host.split(".")):
        return "?"
    return "" if host.lower() == name.removesuffix(".").lower() else host.lower()


def plain_port(address, name, headers=(), port=80, timeout=15):
    """What the proxy's plain port says in http, asked for this site: "onward" where it leads on to https at this site's own name,
    "away" and the other name, "unclear" for an uncertain or unsuitable destination,
    "turned" for a matching refusal, "unlocked" for another mention of INTEVIA, "plain" for anything else that takes the connection, "silent" where nothing does, and "noway" where this PC cannot get there."""
    connection = http.client.HTTPConnection(address, port, timeout=timeout)
    try:
        connection.connect()
    except OSError as failed:
        return "noway" if failed.errno in NO_WAY else "silent"
    try:
        connection.request("GET", "/login/", headers={**BROWSER, **dict(headers), "Host": name})
        answer = connection.getresponse()
        led = _leads_to(answer.headers.get_all("Location"), name) if answer.status in (301, 302, 303, 307, 308) else None
        if led == "?":
            return "unclear"
        if led is not None:
            return "away " + led if led else "onward"
        body = answer.read(200000).decode("utf-8", "replace")
        return "turned" if _turned_away(answer.status, body) else "unlocked" if "INTEVIA" in body else "plain"
    except (OSError, http.client.HTTPException):
        return "plain"
    finally:
        connection.close()


def page(kind, status, body, *_):
    # Whether an answer is INTEVIA's sign-in page.
    return kind == "answer" and status == 200 and "INTEVIA" in body and "<form" in body


def judge(front, back):
    """One word of SAID, from what the front and one address at the back answered."""
    if not page(*front):
        return "absent"
    kind, status, body, _, ours = back
    refusal = lambda word: word if ours else "elsewhere"
    if kind == "certificate":
        return refusal(kind)
    if kind != "answer":
        return kind
    if _turned_away(status, body):
        return "half"
    if status == 400 and "certificate" in body.lower() and "INTEVIA" not in body:
        return refusal("certificate")
    if status in (401, 403) and "INTEVIA" not in body:
        return refusal("refused")
    # Any other page of INTEVIA's, a held or failed one too, means that the stranger got through.
    return "open" if "INTEVIA" in body else "strange"


def addresses(home, port):
    """Every address that this name has, each once. None where there is no such name."""
    try:
        return list(dict.fromkeys(found[4][0] for found in socket.getaddrinfo(home, port, type=socket.SOCK_STREAM)))
    except (socket.gaierror, UnicodeError):
        return []


def door(front, name, home, port=443, say=print, *, proxies, site_port=8080, plain=80, found=None):
    """One word of SAID for all the doors: the gravest of what every address answered. found, a list, is given each fault of a plain port."""
    words = []
    for address in addresses(home, port):
        reached = False
        for visitor, headers in VISITORS if proxies > 1 else (("as every visitor", {}),):
            back = ask(address, name, headers, port=port)
            reached = reached or back[0] not in ("silent", "noway")
            if proxies > 1:
                words.append(judge(front, back))
            elif back[0] in ("silent", "noway"):
                words.append(back[0])
            else:  # The front door itself. That it opens, under the site's own certificate, shows that this is the home.
                words.append("past" if page(*back) and back[4] else "nothome")
            say(f"Straight to {address}, {visitor}: {back[0]} {back[1] or ''}".rstrip())
            if back[0] == "answer" and not back[3]:
                say("  Its certificate is not one this PC trusts. That is no protection: a stranger simply goes on.")
        own = own_port(address, site_port)
        say(f"The site's own port, {address} port {site_port}: " + {"bare": "INTEVIA answers", "beside": "something answers", "silent": "no answer", "noway": "no way there"}[own])
        if own in ("bare", "beside") or own == "noway" and not reached:
            words.append(own)  # Where the proxy at this address was reached, a port that cannot be is one that a firewall shuts.
        for visitor, headers in VISITORS:
            answer = plain_port(address, name, headers, plain)
            said, _, where = answer.partition(" ")
            say(f"The plain port, {address} port {plain}, {visitor}: " + {"onward": "leads on to https", "away": f"leads to https at {where}, which is not this site",
                                                                          "unclear": "no single clear redirect to this name on port 443",
                                                                          "turned": "matches INTEVIA's refusal over http", "unlocked": "reply mentions INTEVIA over http",
                                                                          "plain": "something answers over http", "silent": "no answer", "noway": "no way there"}[said])
            if said in PLAIN_FAULTS and found is not None and answer not in found:
                found.append(answer)
            if said in ("unlocked", *PLAIN_FAULTS) or said == "noway" and not reached:
                words.append(said)
    if not page(*front):
        # An open port is said even then: it is open all the same.
        return next((word for word in ("bare", "unlocked") if word in words), "absent")
    word = min(words, key=GRAVEST.index) if words else "nowhere"
    return "both" if word == "half" and PLAIN_FAULTS.keys() & set(words) else word


def told(word, found=()):
    # The number it ends with, and its words with what was found at the plain ports put in.
    code, words = SAID[word]
    kinds = {one.partition(" ")[0] for one in found}
    words = words.replace("{fault}", ", and ".join(said for kind, said in PLAIN_FAULTS.items() if kind in kinds))
    return code, words.replace("{where}", " and ".join(one.partition(" ")[2] for one in found if " " in one))


def main():
    given = argparse.ArgumentParser(description="Try the second home's back door as a stranger would.")
    given.add_argument("name")
    given.add_argument("home")
    given.add_argument("--proxies", type=int, choices=(1, 2, 3), required=True, help="the same number as INTEVIA_PROXIES")
    given.add_argument("--front")
    given.add_argument("--port", type=int, default=443)
    given.add_argument("--front-port", type=int, default=443)
    given.add_argument("--site-port", type=int, default=8080)
    given.add_argument("--plain-port", type=int, default=80)
    args = given.parse_args()
    front = ask(args.front or args.name, args.name, port=args.front_port)
    print("The right way:", front[0], front[1] or "")
    found = []
    code, words = told(door(front, args.name, args.home, args.port, proxies=args.proxies, site_port=args.site_port, plain=args.plain_port, found=found), found)
    print(words)
    sys.exit(code)


if __name__ == "__main__":
    main()
