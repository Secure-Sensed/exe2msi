(() => {
  "use strict";

  const form = document.getElementById("login-form");
  const username = document.getElementById("username");
  const password = document.getElementById("password");
  const toggle = document.getElementById("toggle-password");
  const submitBtn = document.getElementById("submit-btn");
  const errorBox = document.getElementById("login-error");
  const errorText = document.getElementById("login-error-text");

  function showError(message) {
    errorText.textContent = message;
    errorBox.hidden = false;
    errorBox.classList.remove("shake");
    void errorBox.offsetWidth;
    errorBox.classList.add("shake");
  }

  function clearError() {
    errorBox.hidden = true;
    errorText.textContent = "";
  }

  toggle.addEventListener("click", () => {
    const showing = password.type === "text";
    password.type = showing ? "password" : "text";
    toggle.setAttribute("aria-label", showing ? "Show password" : "Hide password");
    toggle.setAttribute("aria-pressed", String(!showing));
    password.focus();
  });

  [username, password].forEach((input) => {
    input.addEventListener("input", clearError);
  });

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    clearError();

    const user = username.value.trim();
    const pass = password.value;
    if (!user || !pass) {
      showError("Enter both your username and password.");
      (!user ? username : password).focus();
      return;
    }

    submitBtn.disabled = true;
    submitBtn.classList.add("loading");
    submitBtn.querySelector(".submit-label").textContent = "Signing in";

    try {
      const res = await fetch("/api/login", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        credentials: "same-origin",
        body: JSON.stringify({ username: user, password: pass }),
      });
      let data = {};
      try { data = await res.json(); } catch (_) { /* ignore */ }

      if (!res.ok) {
        if (res.status === 429) {
          showError("Too many attempts. Please wait a few minutes before trying again.");
        } else if (res.status === 503) {
          showError("Sign-in is not configured on this server yet.");
        } else {
          showError(data.error || "Invalid username or password.");
        }
        password.value = "";
        password.focus();
        submitBtn.disabled = false;
        submitBtn.classList.remove("loading");
        submitBtn.querySelector(".submit-label").textContent = "Sign in";
        return;
      }

      submitBtn.querySelector(".submit-label").textContent = "Welcome back";
      window.location.replace("/");
    } catch (_) {
      showError("Unable to reach the server. Check your connection and try again.");
      submitBtn.disabled = false;
      submitBtn.classList.remove("loading");
      submitBtn.querySelector(".submit-label").textContent = "Sign in";
    }
  });

  username.focus();
})();
