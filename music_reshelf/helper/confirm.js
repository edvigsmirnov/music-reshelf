// The helper's own window: names the page that asks for the sign-in and sends the user's answer to the worker.

const KEEP_ALIVE_MS = 10_000; // the worker stops after 30 s without events

async function askWorker() {
  return chrome.runtime.sendMessage({ type: "prompt" });
}

function answer(allow) {
  document.getElementById("buttons").hidden = true;
  chrome.runtime.sendMessage({ type: "answer", allow });
}

async function show() {
  const { origin } = await askWorker();
  const question = document.getElementById("question");
  if (!origin) {
    question.textContent = "This request has expired. Start the sign-in again in Music ReShelf.";
    return;
  }
  question.replaceChildren("Music ReShelf at ", Object.assign(document.createElement("b"), { textContent: origin }),
    " asks for your YouTube Music sign-in.");
  document.getElementById("detail").hidden = false;
  document.getElementById("buttons").hidden = false;
  document.getElementById("deny").onclick = () => answer(false);
  document.getElementById("allow").onclick = () => answer(true);
  setInterval(askWorker, KEEP_ALIVE_MS);
}

show();
