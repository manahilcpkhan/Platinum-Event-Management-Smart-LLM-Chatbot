# 🪐 Platinum Event Management Smart LLM Assistant with Google Services Outreach Automation

An intelligent, context-aware event planning assistant backend built with **FastAPI**. This system utilizes a state-of-the-art prompt-driven architecture combined with a Retrieval-Augmented Generation (RAG) pipeline to gracefully guide clients through event discovery, soft lead capture, and automated Google Calendar scheduling without the rigidity of traditional hardcoded state machines.

---

## 🚀 Key Features

* **Pure Prompt-Driven Router:** Operates without rigid python conditional loops, allowing the LLM to handle back-and-forth chatter, out-of-order data entry, and natural conversational detours fluidly.
* **🛡️ Non-Destructive Memory Guard:** Features an intentional memory vault that prevents subsequent blank, null, or stringified placeholder extraction passes from corrupting or erasing previously saved state criteria.
* **Contextual Entity Extraction:** Tracks the assistant's previous question dynamically, allowing it to correctly map ambiguous single-word or raw numerical answers (e.g., matching `"50"` to `guest_count`).
* **Enriched Integrations Engine:** * **Google Sheets:** Logs complete 12-parameter user specifications (vibe, indoor/outdoor, layout, guest tier) seamlessly.
    * **Google Calendar:** Handles conflict checks, real-time slot availability, and past-date protection checks.
    * **SMTP Mailer:** Dispatches beautifully formatted responsive HTML confirmation summaries containing custom event design specifications.
* **Geographic Scope Shielding:** Instantly intercepts international queries to enforce operational boundaries exclusively within the United States.
* **Resilient LLM Fallbacks:** Streams text via Gemini 1.5 Flash as the primary engine with automatic runtime fallback to a Llama 3.3 70B Groq deployment during unexpected rate limits or outages.

---

## 🛠️ System Architecture & Data Flow

1. **User Message Inbound:** The chat client sends a message containing a `session_id`.
2. **Contextual History Pass:** The backend pulls the last 6 turns and extracts the most recent question asked by the assistant.
3. **Information Extraction:** The LLM processes the message and fills out an `EventEntities` schema based on the context of the question asked.
4. **Memory Guard Check:** Valid entries are locked into session memory; null or blank slots are completely filtered out to prevent data corruption.
5. **Dynamic Prompt Assembly:** The remaining missing fields are dynamically calculated and passed directly into the system instructions.
6. **Response Generation:** Samantha responds with an ultra-short, concise, elegant reply and streams the output back to the client.

---

## 📋 Prerequisites & Environment Setup

1. Create and activate a virtual environment.
2. Install dependencies:
   ```bash
   pip install -r requirements.txt
   ```
3. Create a `.env` file with your API keys:
   ```env
   GEMINI_API_KEY=your_gemini_key
   GROQ_API_KEY=your_groq_key
   ```
4. Run the app:
   ```bash
   uvicorn main:app --reload
   ```
