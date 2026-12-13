Handle more malformed data of devices and control points, instead of letting an unexpected exception escape:

- A date/time value which is too short to be valid, such as an empty one, is an invalid value. It raised an ``IndexError``, which lost the whole event.
- A media position or duration which is too large is unknown (``None``), instead of raising an ``OverflowError``.
- An event which is not valid XML is answered with 400 Bad Request. If such an event arrived before the response to the subscription, subscribing failed.
- XML with an entity declaration, which is refused, raises an ``UpnpXmlContentError`` for descriptions and action responses. In non-strict mode a service with such a description is created without actions and state variables, like for other invalid XML.
- ``UpnpServer`` answers a SUBSCRIBE with a too large ``TIMEOUT`` with 400 Bad Request, instead of 500.
