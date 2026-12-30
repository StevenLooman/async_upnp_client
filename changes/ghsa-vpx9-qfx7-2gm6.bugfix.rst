**Only accept locations with an ASCII host (GHSA-vpx9-qfx7-2gm6, CWE-918)**

``is_valid_location()`` accepted hosts such as ``127。0。0。1``, ``169。254。169。254`` or ``１２７.0.0.1`` as DNS names, but aiohttp maps these to regular IP addresses. The description was then fetched from the loopback or link-local address. The zone of an IPv6 address was also decoded as if it were percent-encoded, so that addresses such as ``::1%01`` or ``::ffff:169.254.169.254%01`` passed as well.

The host of a location now has to consist of ASCII letters, digits, ``.``, ``-`` and ``_``, or be an IPv6 address with an optional zone, which is ignored in the check. RFC 3986 does not allow Unicode characters in a URL. Devices which advertise a location with an internationalised domain name have to use its ASCII form, such as ``xn--bcher-kva.lan`` for ``bücher.lan``; they are ignored otherwise.

IPv4-compatible IPv6 addresses such as ``::127.0.0.1`` and the names ``ip6-localhost`` and ``ip6-loopback`` are now rejected too. A location with a percent-encoded null character is rejected, instead of raising a ``ValueError``.
