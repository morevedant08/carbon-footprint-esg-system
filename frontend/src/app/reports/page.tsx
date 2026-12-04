"use client";

import React, { useState } from "react";
import { useMutation } from "@tanstack/react-query";
import { api } from "@/lib/api";
import BackendBanner from "@/components/BackendBanner";
import Pill from "@/components/Pill";
import {
  FileSpreadsheet,
  Download,
  FileCheck,
  RefreshCw,
  Search,
  CheckCircle2,
  AlertTriangle,
  FileText,
} from "lucide-react";

interface ReportError extends Error {
  status?: number;
  candidates?: string[];
}

export default function ReportsPage() {
  const [companyFilter, setCompanyFilter] = useState("Aarti Industries Ltd");
  const [downloadSuccess, setDownloadSuccess] = useState<string | null>(null);
  const [lookupError, setLookupError] = useState<{
    status: number;
    detail: string;
    candidates?: string[];
  } | null>(null);

  const mutation = useMutation<string, ReportError, string | undefined>({
    mutationFn: async (company?: string) => {
      const blob = await api.generateReport(company);
      const url = window.URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      const timestamp = new Date().toISOString().slice(0, 10);
      const trimmed = company?.trim();
      const cleanName = trimmed
        ? trimmed.replace(/[^A-Za-z0-9._-]+/g, "_").replace(/^_+|_+$/g, "") || "Company"
        : "Portfolio";
      const filename = `Scope3_Report_${cleanName}_${timestamp}.pdf`;
      a.download = filename;
      document.body.appendChild(a);
      a.click();
      a.remove();
      window.URL.revokeObjectURL(url);
      return filename;
    },
    onSuccess: (filename) => {
      setLookupError(null);
      setDownloadSuccess(filename);
    },
    onError: (err) => {
      if (err.status === 404 || err.status === 409) {
        setLookupError({
          status: err.status,
          detail: err.message,
          candidates: err.candidates,
        });
      } else {
        setLookupError(null);
      }
    },
  });

  const handleGenerate = (company?: string) => {
    setDownloadSuccess(null);
    setLookupError(null);
    mutation.mutate(company);
  };

  const handleCandidateSelect = (candidateName: string) => {
    setCompanyFilter(candidateName);
    handleGenerate(candidateName);
  };

  const sampleCompanies = [
    "Aarti Industries Ltd",
    "ENGIE",
    "DERICHEBOURG",
    "Unipres Corporation",
    "Japan Metropolitan Fund Investment",
  ];

  const isConnectionOrServerError =
    Boolean(mutation.error) &&
    mutation.error?.status !== 404 &&
    mutation.error?.status !== 409;

  return (
    <div className="space-y-6">
      {/* Header */}
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4 pb-2 border-b border-slate-800/80">
        <div>
          <div className="flex items-center gap-2">
            <h1 className="text-xl sm:text-2xl font-bold tracking-tight text-white">
              Reports
            </h1>
            <Pill variant="real-disclosure" label="Decision-support estimate" />
          </div>
          <p className="mt-1 text-xs text-slate-400">
            Generate a short PDF with the model estimate, its range, its reliability and the limits of the data.
          </p>
        </div>

        <div className="flex items-center gap-2">
          <Pill variant="deterministic" label="Report export" />
          <Pill variant="selected" label="A4 report" />
        </div>
      </div>

      <BackendBanner
        forcedError={isConnectionOrServerError}
        errorMessage={mutation.error?.message}
        onRetry={() => handleGenerate(companyFilter)}
      />

      {/* Generator Control Card */}
      <div className="card-surface p-6 space-y-5">
        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
          <div>
            <h3 className="text-sm font-semibold text-slate-100 flex items-center gap-2">
              <FileSpreadsheet className="w-4 h-4 text-sky-400" />
              Generate Scope 3 PDF Report
            </h3>
            <p className="text-xs text-slate-400 mt-0.5">
              Exports a 2-page company decision-support estimate (with live model range, tier basis, warnings, segment accuracy, and limits) or a 1–2 page portfolio model summary.
            </p>
          </div>

          <button
            type="button"
            onClick={() => handleGenerate(companyFilter)}
            disabled={mutation.isPending}
            className="cursor-pointer px-4 py-2 rounded bg-sky-600 hover:bg-sky-500 text-white font-medium text-xs flex items-center gap-2 transition-colors disabled:opacity-50 shrink-0"
          >
            {mutation.isPending ? (
              <>
                <RefreshCw className="w-3.5 h-3.5 animate-spin" />
                <span>Generating PDF...</span>
              </>
            ) : (
              <>
                <Download className="w-3.5 h-3.5" />
                <span>Generate & Download PDF</span>
              </>
            )}
          </button>
        </div>

        {/* Company Filter Input */}
        <div className="pt-3 border-t border-[#1f2735] space-y-3">
          <label className="block text-xs font-medium text-slate-300">
            Company Filter (Optional)
          </label>
          <div className="flex flex-col sm:flex-row gap-3">
            <div className="relative flex-1">
              <Search className="w-4 h-4 text-slate-500 absolute left-3 top-2.5" />
              <input
                type="text"
                value={companyFilter}
                onChange={(e) => {
                  setCompanyFilter(e.target.value);
                  if (lookupError) setLookupError(null);
                }}
                placeholder="Enter company name (or leave empty for portfolio summary)"
                className="w-full pl-9 pr-3 py-2 rounded bg-[#0b0f15] border border-[#232d3f] text-slate-100 text-xs focus:outline-none focus:border-sky-500"
              />
            </div>
            <button
              type="button"
              onClick={() => handleGenerate(undefined)}
              disabled={mutation.isPending}
              className="cursor-pointer px-3.5 py-2 rounded bg-[#131b26] hover:bg-[#1a2535] text-slate-300 text-xs border border-[#222c3d] transition-colors"
            >
              Export Portfolio Summary (No Company)
            </button>
          </div>

          {/* Quick Select Buttons */}
          <div className="flex flex-wrap items-center gap-2 pt-1">
            <span className="text-[11px] text-slate-400">
              Sample Companies:
            </span>
            {sampleCompanies.map((c) => (
              <button
                key={c}
                type="button"
                onClick={() => {
                  setCompanyFilter(c);
                  setLookupError(null);
                }}
                className={`cursor-pointer px-2.5 py-1 text-[11px] rounded border transition-colors ${
                  companyFilter === c
                    ? "bg-[#14233a] border-sky-600/70 text-sky-200 font-medium"
                    : "bg-[#0c1017] border-[#1f2735] text-slate-400 hover:text-slate-200"
                }`}
              >
                {c}
              </button>
            ))}
          </div>
        </div>

        {/* Lookup 404 / 409 Message & Candidate Selector */}
        {lookupError && (
          <div className="p-3.5 rounded bg-[#1c1610] border border-amber-700/70 space-y-2.5 text-xs">
            <div className="flex items-start gap-2 text-amber-200">
              <AlertTriangle className="w-4 h-4 text-amber-400 shrink-0 mt-0.5" />
              <span>{lookupError.detail}</span>
            </div>
            {lookupError.status === 409 &&
              lookupError.candidates &&
              lookupError.candidates.length > 0 && (
                <div className="flex flex-wrap items-center gap-2 pl-6">
                  {lookupError.candidates.map((candidate) => (
                    <button
                      key={candidate}
                      type="button"
                      onClick={() => handleCandidateSelect(candidate)}
                      disabled={mutation.isPending}
                      className="cursor-pointer px-2.5 py-1 text-[11px] rounded bg-[#14233a] hover:bg-[#1b3050] border border-sky-600/60 text-sky-200 transition-colors"
                    >
                      {candidate}
                    </button>
                  ))}
                </div>
              )}
          </div>
        )}

        {/* Success Download Banner */}
        {downloadSuccess && (
          <div className="p-3.5 rounded bg-[#0f2137] border border-sky-800/80 flex items-center justify-between text-xs">
            <div className="flex items-center gap-2 text-sky-200">
              <FileCheck className="w-4 h-4 text-sky-400" />
              <span>
                Report compiled successfully and downloaded: <strong>{downloadSuccess}</strong>
              </span>
            </div>
            <button
              type="button"
              onClick={() => handleGenerate(companyFilter)}
              className="cursor-pointer text-sky-400 hover:underline font-medium"
            >
              Download again
            </button>
          </div>
        )}
      </div>

      {/* Report Structure & Limitations Cards */}
      <div className="grid grid-cols-1 md:grid-cols-2 gap-6">
        {/* Left: What's in the Report */}
        <div className="card-surface p-5 space-y-3">
          <h3 className="text-sm font-semibold text-slate-100 flex items-center gap-2">
            <FileText className="w-4 h-4 text-sky-400" />
            PDF Report Structure & Contents
          </h3>
          <p className="text-xs text-slate-400 leading-relaxed">
            Generated dynamically from the clean model artifacts and live prediction endpoint logic:
          </p>

          <ul className="space-y-2.5 text-xs text-slate-300 pt-1">
            <li className="flex items-start gap-2">
              <CheckCircle2 className="w-3.5 h-3.5 text-sky-400 shrink-0 mt-0.5" />
              <div>
                <strong className="text-slate-200">Company Report (2 pages, when company specified):</strong> Page 1 shows reported Scope 1, 2, 3 disclosures vs. the model Scope 3 estimate with its 80% empirical range, reliability tier and basis, active warnings, and which inputs were used. Page 2 summarizes matched segment out-of-fold R², deployed XGBoost CV R², the COGEM independent check, and data limits.
              </div>
            </li>
            <li className="flex items-start gap-2">
              <CheckCircle2 className="w-3.5 h-3.5 text-sky-400 shrink-0 mt-0.5" />
              <div>
                <strong className="text-slate-200">Portfolio Summary (1–2 pages, no company):</strong> Dataset coverage counts (without summing emissions across self-selected disclosures), the 7-model 5-fold CV comparison table, and the segment out-of-fold R² reliability table.
              </div>
            </li>
            <li className="flex items-start gap-2">
              <CheckCircle2 className="w-3.5 h-3.5 text-sky-400 shrink-0 mt-0.5" />
              <div>
                <strong className="text-slate-200">Traceable Provenance Footer:</strong> Every page lists the data filename, model artifact path, training sample count, git commit hash, and UTC timestamp. Dataset rows are part of the training data, so company estimates from the dataset are optimistic rather than out-of-sample tests.
              </div>
            </li>
          </ul>
        </div>

        {/* Right: Data Sources & Core Limitations */}
        <div className="card-surface p-5 space-y-3">
          <div className="flex items-center justify-between">
            <h3 className="text-sm font-semibold text-slate-100 flex items-center gap-2">
              <AlertTriangle className="w-4 h-4 text-amber-400" />
              Data Sources & Limitations
            </h3>
            <Pill variant="moderate-reliability" label="Decision-support estimate" />
          </div>
          <p className="text-xs text-slate-400 leading-relaxed">
            Every PDF includes these four limitations verbatim:
          </p>

          <ul className="space-y-2 text-xs text-slate-300 pt-1">
            <li className="p-2 rounded bg-[#0d1624] border border-sky-800/40">
              1. Self-reported, unaudited disclosures; totals mix reporting boundaries.
            </li>
            <li className="p-2 rounded bg-[#1a1610] border border-amber-700/50 text-amber-200/90">
              2. Very large emitters are under-predicted; check the tier and warnings above.
            </li>
            <li className="p-2 rounded bg-[#111620] border border-[#1f2735]">
              3. Reliability tiers are heuristic and the interval is empirical, with no coverage guarantee.
            </li>
            <li className="p-2 rounded bg-[#111620] border border-[#1f2735]">
              4. Not valid for regulatory filing or assurance.
            </li>
          </ul>
        </div>
      </div>
    </div>
  );
}
