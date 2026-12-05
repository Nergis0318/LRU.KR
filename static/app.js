document.addEventListener("DOMContentLoaded", () => {
    document.getElementById("currentYear").textContent =
        new Date().getFullYear();

    const form = document.getElementById("shorten-form");
    const urlInput = document.getElementById("url");
    const resultContainer = document.getElementById("result-container");
    const shortLinkUrlElement = document.getElementById("short-link-url");
    const qrCodeContainer = document.getElementById("qr-code-container");
    const qrCodeCanvas = document.getElementById("qr-code-canvas");
    const copyButton = document.getElementById("copy-button");
    const downloadQrButton = document.getElementById("download-qr-button");
    const submitButton = form.querySelector('button[type="submit"]');

    const notification = document.getElementById("notification");
    const notificationMessage = document.getElementById("notification-message");
    let notificationTimeout;

    function showNotification(message, isError = true) {
        clearTimeout(notificationTimeout);
        notificationMessage.textContent = message;

        notification.classList.remove("bg-red-600", "bg-green-500", "opacity-0");
        notification.classList.add(
            isError ? "bg-red-600" : "bg-green-500",
            "opacity-100",
        );

        notificationTimeout = setTimeout(() => {
            notification.classList.add("opacity-0");
            notification.classList.remove("opacity-100");
        }, 3000);
    }

    function generateQRCode(urlToEncode) {
        if (!urlToEncode || typeof QRCode === "undefined") {
            qrCodeContainer.style.display = "none";
            return;
        }
        qrCodeContainer.style.display = "flex";
        QRCode.toCanvas(
            qrCodeCanvas,
            urlToEncode,
            {
                width: 160,
                margin: 1,
                errorCorrectionLevel: "H",
                color: {
                    dark: "#1e293b",
                    light: "#ffffff",
                },
            },
            (error) => {
                if (error) {
                    console.error("QR Code generation error:", error);
                    showNotification("QR 코드 생성에 실패했습니다.");
                    qrCodeContainer.style.display = "none";
                } else {
                    qrCodeContainer.style.display = "flex";
                }
            },
        );
    }

    function legacyCopy(text) {
        const tempInput = document.createElement("input");
        tempInput.value = text;
        document.body.appendChild(tempInput);
        tempInput.select();
        const ok = document.execCommand("copy");
        document.body.removeChild(tempInput);
        if (!ok) {
            throw new Error("execCommand copy failed");
        }
    }

    copyButton.addEventListener("click", async () => {
        const text = shortLinkUrlElement.href;
        try {
            if (navigator.clipboard && navigator.clipboard.writeText) {
                await navigator.clipboard.writeText(text);
            } else {
                legacyCopy(text);
            }
            showNotification("복사되었습니다!", false);
            copyButton.textContent = "Copied!";
            setTimeout(() => {
                copyButton.textContent = "복사하기";
            }, 2000);
        } catch (err) {
            console.error("Failed to copy: ", err);
            showNotification("복사에 실패했습니다.");
        }
    });

    downloadQrButton.addEventListener("click", () => {
        const dataURL = qrCodeCanvas.toDataURL("image/png");
        const link = document.createElement("a");
        link.download = "lru_qr_code.png";
        link.href = dataURL;
        document.body.appendChild(link);
        link.click();
        document.body.removeChild(link);
    });

    form.addEventListener("submit", async (e) => {
        e.preventDefault();
        const originalUrl = urlInput.value.trim();

        let parsedInput;
        try {
            parsedInput = new URL(originalUrl);
        } catch {
            parsedInput = null;
        }
        if (
            !parsedInput ||
            (parsedInput.protocol !== "http:" &&
                parsedInput.protocol !== "https:")
        ) {
            showNotification(
                "유효한 HTTP/HTTPS URL 형식이어야 합니다 (예: https://example.com)",
            );
            return;
        }

        const selectedType =
            form.querySelector('input[name="shorten-type"]:checked')?.value ||
            "default";

        const turnstileToken = form.querySelector(
            '[name="cf-turnstile-response"]',
        )?.value;
        if (!turnstileToken) {
            showNotification("봇 확인이 완료되지 않았습니다. 잠시 후 다시 시도해주세요.");
            return;
        }

        submitButton.disabled = true;
        submitButton.textContent = "처리 중...";
        resultContainer.classList.add("hidden");
        resultContainer.classList.remove("flex");

        try {
            const response = await fetch("/api/shorten/web", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({
                    url: originalUrl,
                    shorten_type: selectedType,
                    "cf-turnstile-response": turnstileToken,
                }),
            });

            if (response.ok) {
                const data = await response.json();
                const parsedShort = new URL(
                    data.short_link,
                    window.location.origin,
                );
                if (window.location.protocol === "https:") {
                    parsedShort.protocol = "https:";
                }

                shortLinkUrlElement.href = parsedShort.href;
                shortLinkUrlElement.textContent =
                    parsedShort.host +
                    parsedShort.pathname +
                    parsedShort.search +
                    parsedShort.hash;

                resultContainer.classList.remove("hidden");
                resultContainer.classList.add("flex");
                generateQRCode(parsedShort.href);
            } else {
                const errorText = await response.text();
                console.error("Shortening failed:", response.status, errorText);
                showNotification(
                    response.status === 429
                        ? "요청이 너무 많습니다. 잠시 후 다시 시도해주세요."
                        : "URL 단축에 실패했습니다. 입력을 확인해주세요.",
                );
            }
        } catch (error) {
            console.error("Request error:", error);
            showNotification("네트워크 오류가 발생했습니다.");
        } finally {
            // Turnstile tokens are single-use; reset the widget so retries get a fresh token.
            window.turnstile?.reset();
            submitButton.disabled = false;
            submitButton.textContent = "단축하기 🚀";
        }
    });
});
