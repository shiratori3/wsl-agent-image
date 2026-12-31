if ($MyInvocation.InvocationName -ne '.') {
    exit (Start-WslPreparation @PSBoundParameters)
}
