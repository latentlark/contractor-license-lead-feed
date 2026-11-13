/usr/bin/python3 platform_tests.py state-WA '{"states":["WA"],"trades":["roofing"],"cities":["Seattle"],"maxResults":3}' > /tmp/t_WA.txt 2>&1 &
/usr/bin/python3 platform_tests.py state-TX '{"states":["TX"],"trades":["hvac"],"counties":["Travis"],"maxResults":3}' > /tmp/t_TX.txt 2>&1 &
/usr/bin/python3 platform_tests.py state-CA '{"states":["CA"],"trades":["solar"],"counties":["San Diego"],"issuedAfter":"90 days","maxResults":3}' > /tmp/t_CA.txt 2>&1 &
/usr/bin/python3 platform_tests.py state-AZ '{"states":["AZ"],"trades":["plumbing"],"cities":["Tucson"],"maxResults":3}' > /tmp/t_AZ.txt 2>&1 &
/usr/bin/python3 platform_tests.py state-OR '{"states":["OR"],"trades":["general"],"cities":["Bend"],"issuedAfter":"2026-01-01","maxResults":3}' > /tmp/t_OR.txt 2>&1 &
/usr/bin/python3 platform_tests.py failure-path '{"states":["WA","TX"],"trades":["electrical"],"maxResults":6,"_simulateSourceFailure":["WA"]}' > /tmp/t_FAIL.txt 2>&1 &
/usr/bin/python3 platform_tests.py time-budget '{"states":["CA","OR"],"trades":["general"],"maxResults":6,"issuedAfter":"3 days","_timeBudgetSecs":20}' > /tmp/t_TIME.txt 2>&1 &
/usr/bin/python3 platform_tests.py enrichment '{"states":["WA","CA"],"trades":["pool"],"counties":["King","Placer"],"maxResults":10,"enrichWebsites":true,"maxWebsiteLookups":10}' > /tmp/t_ENR.txt 2>&1 &
wait
