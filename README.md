# Plant Explorer AI

AI-assisted plant photo identification and educational plant information in English and Tamil.

## Application entry point

The Streamlit Community Cloud app is configured to run `app_public.py`. A historical duplicate entrypoint has been preserved under `backups/`; it is not used by the deployed app.

## Features

- Upload a JPG/JPEG/PNG plant photograph.
- Choose one identification provider: Gemini AI or PlantNet.
- View provider-specific plant suggestions and educational information.
- Explore selected botanical descriptions and scientific publication records when available.
- Use the English or Tamil interface.
- Download plant information as PNG or PDF.

Plant identification is preliminary and can be wrong. PlantNet match scores are similarity/ranking signals, not proof of identity. Never eat, prepare, or use a plant medicinally based only on an AI result. Confirm important identifications with a qualified botanist or other appropriate expert.

## Photo handling and external services

The uploaded photo first reaches this app's hosting service and is sent to the provider the visitor selects after pressing Identify: Google when Gemini AI is selected, or PlantNet when PlantNet is selected. The app keeps a temporary copy in the current session for displaying results and retries; visitors can clear it with the Clear photo and results control. GBIF, PubMed and Crossref lookups use plant names or search terms rather than the uploaded photograph. The application displays a photo-handling notice before upload. Visitors should not upload faces, personal information, or confidential images.

External providers process data under their own terms and privacy policies. Do not submit sensitive or confidential information.

## Configuration

Do not commit API keys or secret values to GitHub.

- Set `GEMINI_API_KEY` as an environment variable for Gemini access.
- Set `PLANTNET_API_KEY` in Streamlit secrets for PlantNet access.

For Streamlit Community Cloud, configure secrets through the app's Secrets settings. Never paste secret values into source code, issues, screenshots, or public logs. Gemini API access is subject to Google's current Gemini API Additional Terms; verify that the intended app audience and use comply before making Gemini publicly available.

## Run locally

1. Create and activate a Python virtual environment.
2. Install dependencies with `pip install -r requirements.txt`.
3. Configure the required provider secrets in your local environment/Streamlit secrets.
4. Run `streamlit run app_public.py`.

The Paar English-to-Tamil translation model is downloaded lazily from its pinned Hugging Face revision when a Tamil PlantNet result needs translation. It is used for short display text and approximate Tamil renderings of names; machine translation may be inaccurate, especially for proper names. Canonical scientific names and source attribution remain available. If local translation is unavailable, the original source text is shown instead.

## Translation model attribution

Tamil display translation uses [Paar English-to-Tamil by Udgam Labs](https://huggingface.co/udgamlabs/Paar-en-ta) (Apache-2.0), pinned to the verified model revision used by this application. Paar's training targets were derived from [IndicTrans2 by AI4Bharat](https://arxiv.org/abs/2305.16307); consult both sources for full attribution and limitations. Machine-translated names and descriptions are approximate and should be checked.

## Limitations

- Identification quality depends on photo quality and the selected provider.
- Scientific names, taxonomic records, and publication search results should be independently checked.
- Automated translation may be imperfect; canonical scientific names and source attribution are retained for traceability.
- This project is educational and is not a substitute for expert botanical, medical, or toxicological advice.

## Separate provider app entrypoints (preview)

The repository keeps `app_public.py` as the combined PlantNet + Gemini reference application. Two additional Streamlit entrypoints reuse the same reviewed application code while exposing only one provider each:

- **PlantNet public app:** display name `Plant Explorer AI — Public`; suggested custom subdomain `plant-explorer-ai-public`; select branch `preview/separate-provider-apps-ui-20261220` and main file path `app_plantnet.py`.
- **Gemini Research preview:** display name `Plant Explorer AI — Research (Private Preview)`; suggested custom subdomain `plant-explorer-ai-research`; select the same preview branch and main file path `app_gemini.py`. Keep this app private and restricted to invited adult reviewers while Google’s API-use clarification remains unresolved. Streamlit Community Cloud currently allows only one private app per workspace.
- **Combined reference app:** continue to use `app_public.py` on the protected `main` branch.

Both entrypoints share the reviewed helper modules, upload validation, session handling, language support, and export implementation. They set a provider mode before running the shared source; the default `app_public.py` mode remains combined.

Configure secrets separately in each Streamlit app's Settings → Secrets:
- PlantNet deployment: `PLANTNET_API_KEY`
- Gemini Research preview: `GEMINI_API_KEY`

Never put API keys in GitHub source files. No Streamlit deployment has been created or live-tested by this branch change.

**Release note:** the Gemini Research entrypoint is a development/preview target only. Do not make it publicly available until the intended audience and use have been clarified against Google's current Gemini API Additional Terms. A separate entrypoint does not itself establish compliance.
