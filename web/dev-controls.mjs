const select = document.getElementById("demo-scenario");
const feedback = document.getElementById("demo-feedback");
window.addEventListener("paddock-status-updated", ({detail}) => {
  select.value = !detail ? "offline" : detail.clients ? "busy" : "empty";
});
select.addEventListener("change", async () => {
  select.disabled = true;
  try {
    const response = await fetch("/dev/scenario", {
      method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify({scenario:select.value}),
    });
    if (!response.ok) throw new Error("Could not change the demo lobby.");
    feedback.textContent = "Demo lobby updated.";
    window.dispatchEvent(new Event("paddock-status-refresh"));
  } catch (error) {
    feedback.textContent = error.message;
  } finally {
    select.disabled = false;
  }
});
