"""
Locust를 사용하는 LRU.KR 부하 테스트 스크립트

사용법:
    locust -f benchmarks/load_test.py --host=http://localhost:2001
"""

import random

from locust import HttpUser, between, task


class LRUKRUser(HttpUser):
    """LRU.KR과 상호작용하는 사용자를 시뮬레이션한다"""

    wait_time = between(1, 3)

    def on_start(self):
        """사용자 세션을 초기화한다"""
        self.short_keys = []

    @task(3)
    def shorten_url(self):
        """단축 URL을 생성한다 (전체 트래픽의 30%)"""
        url = f"https://example.com/page/{random.randint(1, 10000)}"
        response = self.client.post("/api/shorten", json={"url": url})
        if response.status_code == 200:
            short_link = response.json()["short_link"]
            short_key = short_link.split("/")[-1]
            self.short_keys.append(short_key)

    @task(7)
    def redirect(self):
        """리다이렉트를 따라간다 (전체 트래픽의 70%)"""
        if self.short_keys:
            short_key = random.choice(self.short_keys)
            self.client.get(f"/{short_key}", allow_redirects=False)
        else:
            # 아직 키가 없으면 하나 생성한다
            self.shorten_url()

    @task(1)
    def shorten_number(self):
        """숫자 단축 URL을 생성한다 (전체 트래픽의 10%)"""
        url = f"https://example.com/numeric/{random.randint(1, 10000)}"
        response = self.client.post("/api/shorten/number", json={"url": url})
        if response.status_code == 200:
            short_link = response.json()["short_link"]
            short_key = short_link.split("/")[-1]
            self.short_keys.append(short_key)

    @task(1)
    def shorten_emoji(self):
        """이모지 단축 URL을 생성한다 (전체 트래픽의 10%)"""
        url = f"https://example.com/emoji/{random.randint(1, 10000)}"
        response = self.client.post("/api/shorten/emoji", json={"url": url})
        if response.status_code == 200:
            short_link = response.json()["short_link"]
            short_key = short_link.split("/")[-1]
            self.short_keys.append(short_key)

    @task(1)
    def view_metrics(self):
        """메트릭 엔드포인트를 확인한다 (모니터링 시뮬레이션)"""
        self.client.get("/metrics")


class RedirectHeavyUser(HttpUser):
    """읽기 위주 트래픽 패턴을 시뮬레이션한다 (95% 리다이렉트)"""

    wait_time = between(0.5, 2)

    def on_start(self):
        """단축 키 몇 개로 초기화한다"""
        self.short_keys = []
        for i in range(10):
            response = self.client.post(
                "/api/shorten", json={"url": f"https://example.com/{i}"}
            )
            if response.status_code == 200:
                short_link = response.json()["short_link"]
                short_key = short_link.split("/")[-1]
                self.short_keys.append(short_key)

    @task(95)
    def redirect(self):
        """리다이렉트를 따라간다 (전체 트래픽의 95%)"""
        if self.short_keys:
            short_key = random.choice(self.short_keys)
            self.client.get(f"/{short_key}", allow_redirects=False)

    @task(5)
    def shorten_url(self):
        """새 URL을 생성한다 (전체 트래픽의 5%)"""
        url = f"https://example.com/page/{random.randint(1, 100000)}"
        response = self.client.post("/api/shorten", json={"url": url})
        if response.status_code == 200:
            short_link = response.json()["short_link"]
            short_key = short_link.split("/")[-1]
            self.short_keys.append(short_key)
