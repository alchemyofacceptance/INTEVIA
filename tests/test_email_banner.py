from unittest.mock import patch

from django.core import mail as django_mail
from django.test import SimpleTestCase, override_settings

from email_foundation import banner, mail


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
                   INTEVIA_EMAIL_BASE_URL="https://example.invalid")
class EmailBannerTests(SimpleTestCase):
    def test_one_message_has_whole_plain_text_html_and_the_inline_tree(self):
        # Every mail gets the whole original body, legal foot and a related, small HTML alternative.
        body = "A line.\n\nAnother line.\n\nhttps://example.invalid/open?a=1&b=2#example\n\nDo nothing."
        self.assertTrue(mail.send_now("reader@example.invalid", "Subject", body,
                                      title="A title", button="Open your invitation"))
        message, = django_mail.outbox
        self.assertEqual(banner.COMPANY_FOOT,
                         "Open INTEVIA Ltd. Registered in England and Wales, number 17384336. "
                         "Registered office: 71-75 Shelton Street, Covent Garden, London WC2H 9JQ.")
        self.assertEqual(message.body, body + "\n\n" + banner.COMPANY_FOOT)
        mime = message.message()
        self.assertLess(len(mime.as_bytes(linesep="\r\n")), 60_000)
        self.assertEqual([part.get_content_type() for part in mime.walk()],
                         ["multipart/related", "multipart/alternative", "text/plain", "text/html", "image/png"])
        image = mime.get_payload()[1]
        self.assertEqual(image["Content-ID"], "<" + banner.TREE_CID + ">")
        self.assertEqual(image.get_payload(decode=True), banner.TREE_PATH.read_bytes())
        html = message.alternatives[0].content
        self.assertIn("cid:" + banner.TREE_CID, html)
        self.assertIn("Decide together. Remember why.", html)
        self.assertIn(banner.COMPANY_FOOT, html)
        self.assertIn("max-width:600px", html)
        self.assertIn("Open your invitation", html)
        self.assertIn(banner.COPY_ADDRESS, html)
        self.assertIn('href="https://example.invalid/open?a=1&amp;b=2#example"', html)
        self.assertIn("Do nothing.", html)
        self.assertNotIn("Privacy notice", html)

    def test_entered_words_stay_text_and_only_own_standalone_addresses_become_links(self):
        # Subject, title, button and body are escaped; no external image or external link is created.
        subject = '<b>Subject</b>'
        body = '<img src="https://outside.invalid/picture">\n<script>example</script>\nhttps://outside.invalid/page\nhttps://example.invalid/path'
        self.assertTrue(mail.send_now("reader@example.invalid", subject, body, title='<em>Title</em>', button='<b>Open</b>'))
        message, = django_mail.outbox
        self.assertEqual(message.subject, subject)
        html = message.alternatives[0].content
        for text in ("&lt;em&gt;Title&lt;/em&gt;", "&lt;img src=", "&lt;script&gt;example&lt;/script&gt;", "&lt;b&gt;Open&lt;/b&gt;"):
            self.assertIn(text, html)
        self.assertNotIn("<script>", html)
        self.assertNotIn('<img src="https://', html)
        self.assertNotIn('href="https://outside.invalid', html)
        self.assertIn('href="https://example.invalid/path"', html)
        self.assertIn("&lt;b&gt;Subject&lt;/b&gt;", banner.html_body(subject, "Words"))

    def test_failed_or_oversize_banner_sends_plain_text_and_logs_only_the_kind(self):
        # Build failure and oversized multipart both send one intact plain email with the foot.
        for body, failing in (("Words", True), ("<&" * 9000, False)):
            django_mail.outbox.clear()
            with self.subTest(failing=failing), patch.object(
                banner, "html_body", side_effect=OSError("private words") if failing else None,
                wraps=None if failing else banner.html_body
            ), self.assertLogs(mail.log, "WARNING") as logs:
                self.assertTrue(mail.send_now("reader@example.invalid", "Subject", body))
            message, = django_mail.outbox
            self.assertEqual(message.body, banner.plain_body(body))
            self.assertEqual(message.message().get_content_type(), "text/plain")
            self.assertEqual(len(logs.output), 1)
            self.assertNotIn("private words", logs.output[0])
            self.assertNotIn("reader@example.invalid", logs.output[0])

    def test_newline_in_subject_is_still_refused(self):
        # A line break in the subject is refused before the banner or backend is called.
        with self.assertLogs(mail.log, "ERROR") as logs:
            self.assertFalse(mail.send_now("reader@example.invalid", "Subject\nAnother line", "Words"))
        self.assertEqual(django_mail.outbox, [])
        self.assertEqual(logs.output, ["ERROR:intevia.account_mail:An email was not sent (BadHeaderError)."])

    def test_the_privacy_notice_is_at_the_foot_of_both_parts_only_where_its_address_is_set(self):
        # An https address on another host is linked in the plain part and in the HTML part; with no address, neither names it.
        address = "https://www.example.org/privacy?a=1&b=2"
        for value, shown in (("", False), ("http://www.example.org/privacy", False), (address, True)):
            django_mail.outbox.clear()
            with self.subTest(value=value), override_settings(INTEVIA_PRIVACY_NOTICE_URL=value):
                self.assertTrue(mail.send_now("reader@example.invalid", "Subject", "Words"))
                message, = django_mail.outbox
                html = message.alternatives[0].content
                self.assertEqual(message.body.endswith("\nPrivacy notice: " + address), shown)
                self.assertEqual('href="https://www.example.org/privacy?a=1&amp;b=2"' in html, shown)
                self.assertEqual("Privacy notice" in message.body + html, shown)
