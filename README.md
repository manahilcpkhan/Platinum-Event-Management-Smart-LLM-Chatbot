# Platinum Event Management Smart LLM Chatbot

This project contains a FastAPI-based chatbot for Platinum Event Management with:
- AI-powered conversational lead capture
- Google Sheets and Calendar integration
- Retrieval-augmented knowledge base support
- Optional Gemini and Groq model fallback

## Features
- Event inquiry handling
- Lead tracking and booking workflow
- Knowledge-base querying from PDF documents
- REST API interface for chatbot interactions

## Setup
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

## Notes
- Sensitive files such as `.env`, `credentials.json`, and local databases are ignored by Git.
- The repository intentionally excludes legacy folders and mock assets.
