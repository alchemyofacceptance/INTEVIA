"""The check of the second home's back door: each answer is told apart, and only a refusal, with nothing at the site's own port, is called shut."""
import os
import socket
import threading
from unittest.mock import patch

from django.test import SimpleTestCase

from intevia import home_process
from ops.restore import try_the_door as door

NAME = "second.example.org"

PAGE = ("answer", 200, "<h1>INTEVIA</h1><form method=post>", True, True)


class TryTheDoorTests(SimpleTestCase):
    def test_each_answer_has_its_own_word(self):
        """Open, shut, shut by INTEVIA alone, and nothing proved. A certificate that is not trusted changes nothing, and a site that is not there is never a shut door."""
        half = home_process.NOT_THIS_WAY.decode()
        for back, word, code in ((PAGE, "open", 1), (PAGE[:3] + (False, True), "open", 1), (("answer", 429, "INTEVIA. Too many", True, True), "open", 1),
                                 (("answer", 403, half, False, True), "half", 2), (("answer", 503, home_process.NOT_NAMED.decode(), True, True), "half", 2),
                                 (("answer", 403, "Forbidden", False, True), "refused", 0), (("answer", 403, "Forbidden", True, False), "elsewhere", 3),
                                 (("certificate", None, "", False, False), "elsewhere", 3), (("noway", None, "", True, False), "noway", 3),
                                 (("answer", 400, "No required SSL certificate was sent", True, True), "certificate", 0),
                                 (("certificate", None, "", False, True), "certificate", 0), (("silent", None, "", True, True), "silent", 3),
                                 (("strange", None, "", True, True), "strange", 3), (("answer", 404, "not found", True, True), "strange", 3),
                                 (("answer", 502, "Bad gateway", True, True), "strange", 3), (("answer", 200, "Welcome to nginx", True, True), "strange", 3)):
            with self.subTest(back=back):
                self.assertEqual((door.judge(PAGE, back), door.SAID[word][0]), (word, code))
        for front in (("silent", None, "", True, False), ("answer", 503, half, True, True), ("answer", 200, "Welcome to nginx", True, True)):
            with self.subTest(front=front):
                self.assertEqual(door.judge(front, ("silent", None, "", True, False)), "absent")
        self.assertEqual(door.SAID["absent"][0], 3)

    def test_what_it_sends_is_enough_to_pass_a_door_that_is_open(self):
        """The addresses it makes up, with the one the home's proxy adds, are as many as three proxies. So a site that did not watch its door would show the page: the check can fail."""
        for proxies in ("2", "3"):
            for watching, wanted in ((False, "open"), (True, "half")):
                def site(environ, start_response):
                    start_response("200 OK", [])
                    return [PAGE[2].encode()]
                answered = []
                with self.subTest(proxies=proxies, watching=watching), patch.dict(os.environ, INTEVIA_PROXIES=proxies, INTEVIA_OUTER_PROXIES="192.0.2.0/24"), \
                        patch.object(home_process.log, "warning"):
                    if watching:
                        asked = home_process.named(site)
                    else:
                        with patch.object(home_process, "outer", return_value=()):
                            asked = home_process.named(site)
                    body = b"".join(asked({"HTTP_X_FORWARDED_FOR": door.MADE_UP + ", 203.0.113.9", "HTTP_X_FORWARDED_PROTO": "https"},
                                          lambda status, sent: answered.append(int(status[:3]))))
                    self.assertEqual(door.judge(PAGE, ("answer", answered[0], body.decode(), False, True)), wanted)

    def walk(self, answers, front=PAGE, proxies=2, own="silent", plain="onward"):
        # answers: what each address says to a visitor with made-up addresses, and to one with none. own: what the site's own port says there. plain: what the plain port says, to every visitor or to each in turn.
        asked, turns = [], iter(plain * len(answers)) if isinstance(plain, tuple) else None

        def ask(address, name, headers=(), port=443):
            asked.append((address, "X-Forwarded-For" in headers))
            return answers[address][0 if headers else 1]
        with patch.object(door, "addresses", return_value=list(answers)), patch.object(door, "ask", ask), \
                patch.object(door, "own_port", lambda address, port: own.get(address, "silent") if isinstance(own, dict) else own), \
                patch.object(door, "plain_port", lambda *_: next(turns) if turns else plain):
            return door.door(front, NAME, "home.example", say=lambda line: None, proxies=proxies), asked

    def test_shut_is_said_only_where_every_address_refuses_every_visitor(self):
        """A second address that is open, or an open door that turns away made-up addresses alone, is open. A silent one, or one this PC cannot reach, proves nothing."""
        shut, silent, noway = ("answer", 403, "Forbidden", True, True), ("silent", None, "", True, False), ("noway", None, "", True, False)
        for answers, word in (({"192.0.2.1": (shut, shut)}, "refused"), ({"192.0.2.1": (shut, PAGE)}, "open"), ({"192.0.2.1": (PAGE, shut)}, "open"),
                              ({"192.0.2.1": (shut, shut), "2001:db8::1": (shut, PAGE)}, "open"), ({"192.0.2.1": (shut, shut), "192.0.2.2": (silent, silent)}, "silent"),
                              ({"192.0.2.1": (shut, shut), "2001:db8::1": (noway, noway)}, "noway"), ({}, "nowhere")):
            with self.subTest(answers=answers):
                said, asked = self.walk(answers)
                self.assertEqual(said, word)
                self.assertEqual(asked, [(address, made_up) for address in answers for made_up in (True, False)])
                self.assertEqual(door.SAID[word][0] == 0, word == "refused")
        self.assertEqual(self.walk({"192.0.2.1": (shut, shut)}, front=silent)[0], "absent")

    def test_shut_is_said_only_where_the_sites_own_port_did_not_answer(self):
        """With one proxy as with three. A port that INTEVIA answers is open, whatever the proxy says, and one that anything answers is not shut. A port that cannot be reached is shut only where the proxy beside it was."""
        shut, noway = ("answer", 403, "Forbidden", True, True), ("noway", None, "", True, False)
        one, two = "192.0.2.1", "192.0.2.2"
        for proxies, answer, word in ((1, PAGE, "past"), (2, shut, "refused"), (3, shut, "refused")):
            for own, wanted in (("silent", word), ("noway", word), ("bare", "bare"), ("beside", "beside"), ({two: "bare"}, "bare"), ({two: "beside"}, "beside")):
                with self.subTest(proxies=proxies, own=own):
                    said, asked = self.walk({one: (answer, answer), two: (answer, answer)}, proxies=proxies, own=own)
                    self.assertEqual(said, wanted)
                    self.assertEqual(door.SAID[said][0] == 0, wanted == word)
                    self.assertEqual(len(asked), 2 if proxies == 1 else 4)
        self.assertEqual(self.walk({one: (noway, noway)}, proxies=1, own="noway")[0], "noway")
        self.assertEqual(self.walk({one: (PAGE, PAGE)}, front=noway, proxies=1, own="bare")[0], "bare")

    def test_shut_is_said_only_where_the_plain_port_leads_on_or_is_silent(self):
        """The plain port is asked by itself, with one proxy as with three. A page of INTEVIA's over http is open, even where it shows for one visitor alone or the site's front is away. Anything else that stays at http is not shut."""
        shut = ("answer", 403, "Forbidden", True, True)
        for proxies, answer, word in ((1, PAGE, "past"), (3, shut, "refused")):
            for plain, wanted in (("onward", word), ("silent", word), ("noway", word), ("unlocked", "unlocked"), ("plain", "plain"), (("unlocked", "onward"), "unlocked"), (("onward", "plain"), "plain")):
                with self.subTest(proxies=proxies, plain=plain):
                    said, _ = self.walk({"192.0.2.1": (answer, answer)}, proxies=proxies, plain=plain)
                    self.assertEqual((said, door.SAID[said][0]), (wanted, {word: 0, "unlocked": 1, "plain": 3}[wanted]))
        self.assertEqual(self.walk({"192.0.2.1": (shut, shut)}, front=("silent", None, "", True, False), plain="unlocked")[0], "unlocked")

    def test_a_plain_port_that_is_wrong_stands_in_the_first_words(self):
        """The plain port leads to another name, or INTEVIA refuses there. Neither is SHUT, and the words say what is wrong and where it leads. Beside a proxy that let a stranger in, the first words name both faults."""
        shut, half, one = ("answer", 403, "Forbidden", True, True), ("answer", 403, home_process.NOT_THIS_WAY.decode(), True, True), "192.0.2.1"
        away = "away parked.example"
        for back, plain, word, code, begins, holds in (
                (shut, away, "away", 3, "NOTHING PROVED. The proxy's plain port leads visitors away from this site, to https at parked.example.", "this site's own name"),
                (shut, "turned", "turned", 2, "SHUT BY INTEVIA ALONE, AT THE PLAIN PORT.", "reply over http matches INTEVIA's refusal"),
                (half, away, "both", 2, "SHUT BY INTEVIA ALONE, AND THE PLAIN PORT IS NOT RIGHT.", "plain port leads visitors away, to https at parked.example:"),
                (half, "plain", "both", 2, "SHUT BY INTEVIA ALONE, AND THE PLAIN PORT IS NOT RIGHT.", "plain port answers over http and does not lead on to https:"),
                (half, "turned", "both", 2, "SHUT BY INTEVIA ALONE, AND THE PLAIN PORT IS NOT RIGHT.", "plain port returned a reply matching INTEVIA's refusal over http:"),
                (half, "onward", "half", 2, "SHUT BY INTEVIA ALONE. ", "mend the proxy"), (half, "unlocked", "unlocked", 1, "OPEN. STOP", "over http")):
            with self.subTest(plain=plain, word=word):
                found, lines = [], []
                with patch.object(door, "addresses", return_value=[one]), patch.object(door, "ask", return_value=back), \
                        patch.object(door, "own_port", return_value="silent"), patch.object(door, "plain_port", return_value=plain):
                    said = door.door(PAGE, NAME, "home.example", say=lines.append, proxies=2, found=found)
                ends, words = door.told(said, found)
                self.assertEqual((said, ends), (word, code))
                self.assertTrue(words.startswith(begins), words)
                self.assertIn(holds, words)
                self.assertNotIn("{", words)
                self.assertEqual(any("leads to https at parked.example, which is not this site" in line for line in lines), plain == away)

    def test_only_this_sites_own_name_is_led_on(self):
        """Accept a single, clear redirect to this site's HTTPS port. Report only a known other name."""
        for led, wanted in (((f"https://{NAME}/login/",), ""), ((f" HTTPS://{NAME.upper()}:443/",), ""), ((f"https://{NAME}./",), ""), ((f"https://{NAME}?a=1,2",), ""),
                            (("https://parked.example/",), "parked.example"), ((f"https://{NAME}.example/",), NAME + ".example"), (("https://",), "?"),
                            ((f"https://{NAME}@parked.example/",), "?"), ((f"https://parked.example\\@{NAME}/",), "?"),
                            (("https:///parked.example/",), "?"), (("https://[broken/",), "?"), ((f"https://{NAME}/", "https://parked.example/"), "?"),
                            (("http://" + NAME,), None), (("/login/",), None), (None, None)):
            with self.subTest(led=led):
                self.assertEqual(door._leads_to(led and list(led), NAME), wanted)

    def test_a_redirect_to_an_unconfirmed_destination_does_not_pass(self):
        """The trial uses 443. An unsuitable port or an ambiguous answer needs a stop without naming another site."""
        self.assertEqual(door._leads_to([f"https://{NAME}:444/"], NAME), "?")
        shut = ("answer", 403, "Forbidden", True, True)
        half = ("answer", 403, home_process.NOT_THIS_WAY.decode(), True, True)
        for back, word, code in ((shut, "unclear", 3), (half, "both", 2)):
            said, _ = self.walk({"192.0.2.1": (back, back)}, plain="unclear")
            self.assertEqual(said, word)
            ends, text = door.told(said, ["unclear"])
            self.assertEqual(ends, code)
            self.assertIn("443", text)
            self.assertNotIn("{", text)

    def test_a_quotation_is_not_the_refusal(self):
        """Check the status and the entire reply against the two messages from home_process."""
        for status, message in ((403, home_process.NOT_THIS_WAY), (503, home_process.NOT_NAMED)):
            body = message.decode()
            self.assertEqual(door.judge(PAGE, ("answer", status, body, True, True)), "half")
            for code, text in ((200, body), (status, "Help page: " + body), (status, body.splitlines()[0])):
                self.assertEqual(door.judge(PAGE, ("answer", code, text, True, True)), "open")

    def test_silence_alone_does_not_approve_a_move(self):
        """A matching address does not turn a missing reply into a positive result."""
        code, words = door.told("silent")
        self.assertEqual(code, 3)
        self.assertIn("Do not go on", words)
        self.assertNotIn("the door is shut there", words)

    def test_the_plain_port_is_really_asked(self):
        """Real servers on this computer. It is asked in http, for the site's own name, and it is not followed anywhere. Being sent to another http address is not being led on."""
        for reply, wanted in ((b"301 Moved\r\nLocation: https://second.example.org/login/\r\n\r\n", "onward"), (b"308 Moved\r\nLocation: HTTPS://home.example/\r\n\r\n", "away home.example"),
                              (b"301 Moved\r\nLocation: https://second.example.org:444/\r\n\r\n", "unclear"),
                              (b"403 Forbidden\r\n\r\nHelp page: " + home_process.NOT_THIS_WAY, "unlocked"),
                              (b"302 Found\r\nLocation: http://second.example.org/login/\r\n\r\n", "plain"), (b"302 Found\r\nLocation: /login/\r\n\r\n", "plain"),
                              (b"200 OK\r\n\r\n" + PAGE[2].encode(), "unlocked"), (b"403 Forbidden\r\n\r\n" + home_process.NOT_THIS_WAY, "turned"),
                              (b"503 Unavailable\r\n\r\n" + home_process.NOT_NAMED, "turned"), (b"200 OK\r\n\r\n" + home_process.NOT_THIS_WAY + b"INTEVIA <form>", "unlocked"),
                              (b"403 Forbidden\r\n\r\nForbidden", "plain"), (None, "plain")):
            asked = []
            with self.subTest(reply=reply), socket.create_server(("127.0.0.1", 0)) as server:
                def serve():
                    taken, _ = server.accept()
                    with taken:
                        asked.append(taken.recv(9000).decode())
                        if reply is not None:
                            taken.sendall(b"HTTP/1.0 " + reply)
                served = threading.Thread(target=serve, daemon=True)
                served.start()
                self.assertEqual(door.plain_port("127.0.0.1", NAME, door.VISITORS[0][1], server.getsockname()[1], timeout=5), wanted)
                served.join(5)
                self.assertTrue(asked[0].startswith("GET /login/ HTTP/1.1\r\n"))
                self.assertIn(f"\r\nHost: {NAME}\r\n", asked[0])
                self.assertIn("\r\nX-Forwarded-Proto: https\r\n", asked[0])
        with socket.socket() as nobody:
            nobody.bind(("127.0.0.1", 0))
            self.assertEqual(door.plain_port("127.0.0.1", NAME, (), nobody.getsockname()[1], timeout=5), "silent")

    def test_with_one_proxy_a_wrong_address_is_never_shut(self):
        """HOME must show the site's own page with the site's own certificate. Nothing answers at the port 8080 of a stranger's server either, and that says nothing."""
        for answer, word in ((PAGE[:4] + (False,), "nothome"), (("answer", 403, "Forbidden", True, True), "nothome"), (("answer", 200, "Welcome to nginx", True, True), "nothome"),
                             (("silent", None, "", True, False), "silent")):
            with self.subTest(answer=answer):
                said, _ = self.walk({"192.0.2.1": (answer, answer)}, proxies=1)
                self.assertEqual((said, door.SAID[said][0]), (word, 3))

    def test_the_sites_own_port_is_really_asked(self):
        """Real servers on this computer: INTEVIA's health check, a page of INTEVIA's, another program, one that takes the connection and says nothing, and a port where nobody is."""
        for body, wanted in ((b"ready", "bare"), (home_process.NOT_NAMED, "bare"), (b"Welcome", "beside"), (None, "beside")):
            with self.subTest(body=body), socket.create_server(("127.0.0.1", 0)) as server:
                def serve():
                    for _ in range(2):
                        try:
                            taken, _ = server.accept()
                        except OSError:
                            return
                        with taken:
                            taken.recv(9000)
                            if body is not None:
                                taken.sendall(b"HTTP/1.0 200 OK\r\n\r\n" + body)
                threading.Thread(target=serve, daemon=True).start()
                port = server.getsockname()[1]
                self.assertEqual(door.own_port("127.0.0.1", port, timeout=5), wanted)
        with socket.socket() as nobody:
            nobody.bind(("127.0.0.1", 0))
            self.assertEqual(door.own_port("127.0.0.1", nobody.getsockname()[1], timeout=5), "silent")

    def test_it_comes_as_a_browser_does_and_knows_the_sites_certificate(self):
        """It says what a browser says of itself, because many proxies turn away one who says nothing. A certificate names the site itself or by a star, and a longer name that holds it does not."""
        self.assertIn("Mozilla/5.0", door.BROWSER["User-Agent"])
        for named, ours in ((NAME, True), ("*.example.org", True), ("not-" + NAME, False), (NAME + ".example", False), ("example.org", False)):
            with self.subTest(named=named):
                self.assertEqual(door._names(b"0\x82" + bytes([len(named)]) + named.encode() + b"\x01", NAME), ours)
        with patch.object(door.socket, "getaddrinfo", side_effect=door.socket.gaierror):
            self.assertEqual(door.addresses("HOME", 443), [])
