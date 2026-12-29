import unittest

from custom_components.neptune.discovery import ServiceDiscoveryError, parse_internet_services, select_service


def page(links: str, *, extra: str = "") -> bytes:
    return (f'<nav><a href="/portal/internet/nav-service">Not a service card</a></nav>'
            f'<main><section aria-labelledby="services-heading"><h2 id="services-heading">Internet</h2>{links}</section>'
            f'{extra}</main>').encode()


class ServiceDiscoveryTests(unittest.TestCase):
    def test_collects_distinct_services_from_only_the_internet_section(self):
        services = parse_internet_services(page('''
            <a href="/portal/internet/home-service"><span>Example &amp; Home</span><b aria-hidden="true">icon</b></a>
            <a href="https://www.neptune.net.au/portal/internet/office-service/plan"> Office </a>
            <a href="/portal/internet/home-service/plan">Example &amp; Home</a>
            <a href="https://example.invalid/portal/internet/lookalike">Off origin</a>
            <a href="//www.neptune.net.au.example.invalid/portal/internet/lookalike">Off origin</a>
            <a href="/portal/internet/a%2Fb">Invalid ID</a>
            <a href="/portal/internet/hidden-service" hidden>Hidden</a>
            <template><a href="/portal/internet/template-service">Inert</a></template>
            ''', extra='<section aria-label="Phone"><a href="/portal/internet/other">Phone</a></section>'))
        self.assertEqual([(s.name, s.service_id) for s in services], [("Example & Home", "home-service"), ("Office", "office-service")])
        self.assertNotIn("home-service", repr(services))

    def test_selects_only_the_exact_name_and_rejects_ambiguous_matches(self):
        services = parse_internet_services(page('''
            <a href="/portal/internet/one">Example home</a><a href="/portal/internet/two">Example Home</a>
            <a href="/portal/internet/three">Office</a><a href="/portal/internet/four">Office</a>'''))
        self.assertEqual(select_service(services, "Example Home").service_id, "two")
        for name in ("Example", "example home", "Example Home "):
            with self.subTest(name=name), self.assertRaisesRegex(ServiceDiscoveryError, "No internet service"):
                select_service(services, name)
        with self.assertRaisesRegex(ServiceDiscoveryError, "Multiple internet services"):
            select_service(services, "Office")

    def test_recognizes_an_empty_internet_section(self):
        self.assertEqual(parse_internet_services(b'<main><section aria-label="Internet">No services</section></main>'), ())

    def test_rejects_unexpected_page_or_ambiguous_sections(self):
        for body in (b"<main>Please sign in</main>", b"\xff", page("", extra='<section aria-label="Internet"></section>'),
                     b'<main><section aria-labelledby="missing"><h2>Internet</h2></section></main>'):
            with self.subTest(body=body), self.assertRaises(ServiceDiscoveryError):
                parse_internet_services(body)

    def test_rejects_invalid_or_conflicting_labels_for_service_links(self):
        for links in ('<a href="/portal/internet/service"></a>', '<a href="/portal/internet/service">bad\x1b</a>',
                      '<a href="/portal/internet/service">One</a><a href="/portal/internet/service">Two</a>'):
            with self.subTest(links=links), self.assertRaises(ServiceDiscoveryError):
                parse_internet_services(page(links))
