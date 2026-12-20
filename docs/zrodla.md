# Źródła

Te same wpisy co w bibliografii raportu (`report/bib/literatura.bib`).

```bibtex
% Literatura raportu. Styl unsrt: numeracja w kolejności pierwszego cytowania.
% W wykazie pojawiają się tylko pozycje zacytowane w tekście (\cite).
% Dokumentacje internetowe: pole note = data dostępu.

% --- Kubernetes i konteneryzacja ---------------------------------------------

@article{Burns2016,
  author  = {Burns, Brendan and Grant, Brian and Oppenheimer, David and Brewer, Eric and Wilkes, John},
  title   = {Borg, Omega, and Kubernetes},
  journal = {ACM Queue},
  volume  = {14},
  number  = {1},
  pages   = {70--93},
  year    = {2016}
}

@inproceedings{Verma2015,
  author    = {Verma, Abhishek and Pedrosa, Luis and Korupolu, Madhukar and Oppenheimer, David
               and Tune, Eric and Wilkes, John},
  title     = {Large-scale cluster management at {Google} with {Borg}},
  booktitle = {Proceedings of the Tenth European Conference on Computer Systems (EuroSys)},
  year      = {2015}
}

@misc{K8sProbes,
  title        = {Configure Liveness, Readiness and Startup Probes},
  howpublished = {Dokumentacja Kubernetes,
                  \url{https://kubernetes.io/docs/tasks/configure-pod-container/configure-liveness-readiness-startup-probes/}},
  note         = {Dostęp 20.12.2026}
}

@misc{K8sPodLifecycle,
  title        = {Pod Lifecycle},
  howpublished = {Dokumentacja Kubernetes,
                  \url{https://kubernetes.io/docs/concepts/workloads/pods/pod-lifecycle/}},
  note         = {Dostęp 20.12.2026}
}

@misc{K8sDeployment,
  title        = {Deployments},
  howpublished = {Dokumentacja Kubernetes,
                  \url{https://kubernetes.io/docs/concepts/workloads/controllers/deployment/}},
  note         = {Dostęp 20.12.2026}
}

@misc{K8sResources,
  title        = {Resource Management for Pods and Containers},
  howpublished = {Dokumentacja Kubernetes,
                  \url{https://kubernetes.io/docs/concepts/configuration/manage-resources-containers/}},
  note         = {Dostęp 20.12.2026}
}

@misc{K8sTaints,
  title        = {Taints and Tolerations},
  howpublished = {Dokumentacja Kubernetes,
                  \url{https://kubernetes.io/docs/concepts/scheduling-eviction/taint-and-toleration/}},
  note         = {Dostęp 20.12.2026}
}

@misc{K8sVirtualIPs,
  title        = {Virtual IPs and Service Proxies},
  howpublished = {Dokumentacja Kubernetes,
                  \url{https://kubernetes.io/docs/reference/networking/virtual-ips/}},
  note         = {Dostęp 20.12.2026}
}

@misc{K8sEndpointSlices,
  title        = {EndpointSlices},
  howpublished = {Dokumentacja Kubernetes,
                  \url{https://kubernetes.io/docs/concepts/services-networking/endpoint-slices/}},
  note         = {Dostęp 20.12.2026}
}

@misc{Kustomize,
  title        = {Kustomize},
  howpublished = {\url{https://kubectl.docs.kubernetes.io/references/kustomize/}},
  note         = {Dostęp 20.12.2026}
}

@misc{kind,
  title        = {kind -- {Kubernetes} IN {Docker}},
  howpublished = {\url{https://kind.sigs.k8s.io/}},
  note         = {Dostęp 20.12.2026}
}

@misc{K8sPythonClient,
  title        = {{Kubernetes} {Python} Client},
  howpublished = {\url{https://github.com/kubernetes-client/python}},
  note         = {Dostęp 20.12.2026}
}

@misc{OCIImageSpec,
  title        = {{OCI} Image Format Specification},
  howpublished = {Open Container Initiative, \url{https://github.com/opencontainers/image-spec}},
  note         = {Dostęp 20.12.2026}
}

% --- Migawka procesu i odtwarzanie ---------------------------------------------

@misc{CRIU,
  title        = {{CRIU} -- Checkpoint/Restore In Userspace},
  howpublished = {\url{https://criu.org/}},
  note         = {Dostęp 20.12.2026}
}

@misc{K8sCheckpoint,
  title        = {Forensic container checkpointing in {Kubernetes}},
  howpublished = {Blog Kubernetes,
                  \url{https://kubernetes.io/blog/2022/12/05/forensic-container-checkpointing-alpha/}},
  year         = {2022},
  note         = {Dostęp 20.12.2026}
}

@book{Beyer2016,
  editor    = {Beyer, Betsy and Jones, Chris and Petoff, Jennifer and Murphy, Niall Richard},
  title     = {Site Reliability Engineering: How {Google} Runs Production Systems},
  publisher = {O'Reilly Media},
  year      = {2016}
}

@article{Basiri2016,
  author  = {Basiri, Ali and Behnam, Niosha and de Rooij, Ruud and Hochstein, Lorin and Kosewski, Luke
             and Reynolds, Justin and Rosenthal, Casey},
  title   = {Chaos Engineering},
  journal = {IEEE Software},
  volume  = {33},
  number  = {3},
  pages   = {35--41},
  year    = {2016}
}

@book{Humble2010,
  author    = {Humble, Jez and Farley, David},
  title     = {Continuous Delivery: Reliable Software Releases through Build, Test, and Deployment Automation},
  publisher = {Addison-Wesley},
  year      = {2010}
}

% --- Model i dane -------------------------------------------------------------

@inproceedings{Sakurada2014,
  author    = {Sakurada, Mayu and Yairi, Takehisa},
  title     = {Anomaly Detection Using Autoencoders with Nonlinear Dimensionality Reduction},
  booktitle = {Proceedings of the 2nd Workshop on Machine Learning for Sensory Data Analysis (MLSDA)},
  year      = {2014}
}

@inproceedings{Mirsky2018,
  author    = {Mirsky, Yisroel and Doitshman, Tomer and Elovici, Yuval and Shabtai, Asaf},
  title     = {Kitsune: An Ensemble of Autoencoders for Online Network Intrusion Detection},
  booktitle = {Network and Distributed System Security Symposium (NDSS)},
  year      = {2018}
}

@inproceedings{Sommer2010,
  author    = {Sommer, Robin and Paxson, Vern},
  title     = {Outside the Closed World: On Using Machine Learning for Network Intrusion Detection},
  booktitle = {IEEE Symposium on Security and Privacy},
  year      = {2010},
  pages     = {305--316}
}

@article{Neto2023,
  author  = {Neto, Euclides Carlos Pinto and Dadkhah, Sajjad and Ferreira, Raphael and Zohourian, Alireza
             and Lu, Rongxing and Ghorbani, Ali A.},
  title   = {{CICIoT2023}: A Real-Time Dataset and Benchmark for Large-Scale Attacks in {IoT} Environment},
  journal = {Sensors},
  volume  = {23},
  number  = {13},
  pages   = {5941},
  year    = {2023}
}

@misc{CICIoT2023,
  title        = {{CIC IoT} Dataset 2023},
  howpublished = {Canadian Institute for Cybersecurity, University of New Brunswick,
                  \url{https://www.unb.ca/cic/datasets/iotdataset-2023.html}},
  note         = {Dostęp 20.12.2026}
}

@misc{PyTorchSerialization,
  title        = {Serialization semantics},
  howpublished = {Dokumentacja PyTorch, \url{https://pytorch.org/docs/stable/notes/serialization.html}},
  note         = {Dostęp 20.12.2026}
}

@misc{PyTorchLoad,
  title        = {torch.load},
  howpublished = {Dokumentacja PyTorch, \url{https://pytorch.org/docs/stable/generated/torch.load.html}},
  note         = {Dostęp 20.12.2026}
}

@misc{FastAPI,
  title        = {{FastAPI}},
  howpublished = {\url{https://fastapi.tiangolo.com/}},
  note         = {Dostęp 20.12.2026}
}

@article{McHugh2000,
  author  = {McHugh, John},
  title   = {Testing Intrusion Detection Systems: A Critique of the 1998 and 1999 {DARPA} Intrusion Detection
             System Evaluations as Performed by {Lincoln Laboratory}},
  journal = {ACM Transactions on Information and System Security},
  volume  = {3},
  number  = {4},
  year    = {2000},
  pages   = {262--294}
}

% --- Transfer migawki -----------------------------------------------------------

@misc{RFC959,
  author       = {Postel, Jon and Reynolds, Joyce},
  title        = {File Transfer Protocol ({FTP})},
  howpublished = {RFC 959, IETF},
  year         = {1985}
}

@misc{pyftpdlib,
  title        = {pyftpdlib -- {Python} {FTP} server library},
  howpublished = {\url{https://github.com/giampaolo/pyftpdlib}},
  note         = {Dostęp 20.12.2026}
}
```
