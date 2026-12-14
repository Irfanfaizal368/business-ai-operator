"""Initialize loopback Radicale collections without replacing existing events."""

import httpx
from providers import CALENDAR

if __name__ == "__main__":
    with httpx.Client(trust_env=False) as client:
        for method, url in [
            ("MKCOL", CALENDAR.removesuffix("visits/")),
            ("MKCALENDAR", CALENDAR),
        ]:
            check = client.request("PROPFIND", url, headers={"Depth": "0"})
            if check.status_code == 404:
                client.request(method, url).raise_for_status()
            else:
                check.raise_for_status()
        print("Local calendar ready")
