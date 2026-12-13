#!/bin/bash
PESAN=${1:-"Update proyek misi"}
git add .
git commit -m "$PESAN"
git push -u origin main
