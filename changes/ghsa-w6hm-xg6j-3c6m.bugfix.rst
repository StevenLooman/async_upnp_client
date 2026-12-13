**Prevent server-side request forgery through event subscriptions of UpnpServer (GHSA-w6hm-xg6j-3c6m, CWE-918)**

``UpnpServer`` sent the event NOTIFY of a new subscription to the URL in its ``CALLBACK`` header without checking it, and followed redirects of the response. Anyone who could reach the server's HTTP port could make it send requests to its own loopback interface or to other hosts, and learn from the subscription's renewal whether a port was open. This is the class of CVE-2020-12695 ("CallStranger").

A new subscription is now only accepted with a delivery URL that is an ``http`` URL whose host is the IP address of the peer of the connection; otherwise it is answered with 412 Precondition Failed (UDA 1.1 section 4.1.2). The first acceptable delivery URL of ``CALLBACK`` is used, and it is rebuilt from the parsed address, so that the checked host is the host the events are sent to. An IPv6 link-local delivery URL gets the scope of the connection. Event NOTIFYs no longer follow redirects, for which ``HttpRequest`` has a new field ``allow_redirects``.

Control points whose delivery URL names a DNS name, or another address than the one they connect from (for example from behind NAT), are now refused. Behind a reverse proxy the peer is the proxy, which is then the only host events can be sent to.
